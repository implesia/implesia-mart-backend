"""Tests for Phase 2: reusable async email service, password reset, and email verification."""

import base64
import importlib.util
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.auth_token import AuthTokenPurpose, UserAuthToken
from app.models.dropshipping import DropshippingSettings
from app.models.user import User
from app.rate_limit import limiter, password_reset_identifier_key
from app.services import auth_token_service, email_service, turnstile

pytestmark = pytest.mark.asyncio


def _load_migration_0127() -> Any:
    path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0127_email_auth_tokens.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0127", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _CapturedEmail:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _fake_send(
            *,
            to_email: str,
            template: str,
            language: str | None = None,
            context: dict[str, Any] | None = None,
            dev_console_link: str | None = None,
        ) -> bool:
            rendered = email_service.render_template(template, language=language, context=context)
            self.sent.append(
                {
                    "to_email": to_email,
                    "template": template,
                    "language": language,
                    "context": dict(context or {}),
                    "dev_console_link": dev_console_link,
                    "rendered": rendered,
                }
            )
            return True

        monkeypatch.setattr(email_service, "send_email", _fake_send)


def _extract_token(url: str) -> str:
    parsed = urlparse(url)
    tokens = parse_qs(parsed.query).get("token")
    assert tokens and len(tokens) == 1
    return tokens[0]


# ---------------------------------------------------------------------------
# 1. Migration 0127 upgrade + downgrade on empty & populated DB
# ---------------------------------------------------------------------------


def test_migration_0127_upgrade_and_downgrade() -> None:
    mod = _load_migration_0127()
    assert mod.revision == "0127"
    assert mod.down_revision == "0126"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE users ("
                "id VARCHAR(36) PRIMARY KEY, "
                "email VARCHAR(320), "
                "full_name VARCHAR(160) NOT NULL)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO users (id, email, full_name) "
                "VALUES ('u1', 'keep@example.com', 'Existing User')"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        insp = sa.inspect(conn)
        user_cols = {c["name"] for c in insp.get_columns("users")}
        assert "email_verified_at" in user_cols
        assert "user_auth_tokens" in insp.get_table_names()

        row = conn.execute(
            sa.text("SELECT email, email_verified_at FROM users WHERE id = 'u1'")
        ).one()
        assert row == ("keep@example.com", None)

        with Operations.context(ctx):
            mod.downgrade()

        insp2 = sa.inspect(conn)
        assert "user_auth_tokens" not in insp2.get_table_names()
        assert "email_verified_at" not in {c["name"] for c in insp2.get_columns("users")}


# ---------------------------------------------------------------------------
# 2. Email service: SMTP skip, local dev console print, templates, no secrets in logs
# ---------------------------------------------------------------------------


async def test_email_service_skip_local_console_and_no_secrets_in_logs(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Unconfigured SMTP in test mode: skips safely, does NOT print link
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "environment", "test")
    ok = await email_service.send_email(
        to_email="user@example.com",
        template="password_reset",
        language="bn",
        context={"full_name": "Rahim", "reset_url": "https://mart.test/reset?token=SECRET_TOK"},
        dev_console_link="https://mart.test/reset?token=SECRET_TOK",
    )
    assert ok is False
    assert "SECRET_TOK" not in capsys.readouterr().out

    # Unconfigured SMTP in local mode: prints link to console for local testing
    monkeypatch.setattr(settings, "environment", "local")
    ok_local = await email_service.send_email(
        to_email="user@example.com",
        template="password_reset",
        language="en",
        context={"full_name": "Rahim", "reset_url": "https://mart.test/reset?token=LOCAL_TOK"},
        dev_console_link="https://mart.test/reset?token=LOCAL_TOK",
    )
    assert ok_local is False
    assert "LOCAL_TOK" in capsys.readouterr().out

    # Configured SMTP failure: logs error_type WITHOUT smtp_password or raw token
    secret_pw = "super-secret-gmail-app-password-999"
    raw_secret_token = "raw-reset-token-must-never-leak-777"
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "smtp_host", "smtp.gmail.com")
    monkeypatch.setattr(settings, "smtp_user", "mailer@implesia.com")
    monkeypatch.setattr(settings, "smtp_password", SecretStr(secret_pw))

    async def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError(f"SMTP auth failed for {secret_pw} token={raw_secret_token}")

    monkeypatch.setattr(email_service.aiosmtplib, "send", _boom)

    with caplog.at_level(logging.DEBUG):
        ok_fail = await email_service.send_email(
            to_email="victim@example.com",
            template="password_reset",
            language="en",
            context={
                "full_name": "Rahim",
                "reset_url": f"https://mart.implesia.com/reset-password?token={raw_secret_token}",
            },
            dev_console_link=f"https://mart.implesia.com/reset-password?token={raw_secret_token}",
        )
    assert ok_fail is False
    out = capsys.readouterr()
    combined = caplog.text + out.out + out.err
    assert secret_pw not in combined
    assert raw_secret_token not in combined

    # Template registry extensibility (used by future steps e.g. plan reminders)
    email_service.register_template(
        "test_plan_reminder",
        lambda lang, ctx: email_service.RenderedEmail(
            subject="Plan reminder" if lang == "en" else "প্ল্যান রিমাইন্ডার",
            text=f"Days left: {ctx['days']}",
            html=f"<p>Days left: {ctx['days']}</p>",
        ),
    )
    try:
        bn_msg = email_service.render_template(
            "test_plan_reminder", language="bn", context={"days": 3}
        )
        en_msg = email_service.render_template(
            "test_plan_reminder", language="en", context={"days": 3}
        )
        assert bn_msg.subject == "প্ল্যান রিমাইন্ডার"
        assert en_msg.subject == "Plan reminder"
    finally:
        email_service.EMAIL_TEMPLATES.pop("test_plan_reminder", None)


# ---------------------------------------------------------------------------
# 3. Forgot password: generic response, token hash >= 32 bytes, staff excluded,
#    older token invalidated, single use, expiry, session revocation, password-changed email
# ---------------------------------------------------------------------------


async def test_forgot_and_reset_password_end_to_end(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert auth_headers  # seeds superadmin staff user
    captured = _CapturedEmail()
    captured.install(monkeypatch)

    phone = f"017{uuid.uuid4().int % 100_000_000:08d}"
    email = f"reset-{uuid.uuid4().hex[:8]}@example.com"
    old_pw = "OldPass123!"
    new_pw = "NewPass456!"

    # Register customer with email -> triggers initial verification email
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Karim Hasan",
            "phone": phone,
            "email": email,
            "password": old_pw,
        },
    )
    assert reg.status_code == 201, reg.text
    old_access = reg.json()["access_token"]
    old_refresh = reg.json()["refresh_token"]
    assert len(captured.sent) == 1
    assert captured.sent[0]["template"] == "email_verification"
    captured.sent.clear()

    # Unknown identifier -> generic 200 response, no email
    r_unknown = await client.post(
        "/api/v1/customer/auth/forgot-password",
        json={"identifier": "nobody-here@example.com"},
    )
    assert r_unknown.status_code == 200
    assert captured.sent == []

    # Customer WITHOUT email -> identical generic 200 response, no email
    no_email_phone = f"018{uuid.uuid4().int % 100_000_000:08d}"
    reg_no_email = await client.post(
        "/api/v1/customer/auth/register",
        json={"full_name": "Phone Only", "phone": no_email_phone, "password": old_pw},
    )
    assert reg_no_email.status_code == 201
    r_no_email = await client.post(
        "/api/v1/customer/auth/forgot-password",
        json={"identifier": no_email_phone},
    )
    assert r_no_email.status_code == 200
    assert r_no_email.json() == r_unknown.json()
    assert captured.sent == []

    # Staff/admin account -> out of scope, identical generic 200, no email, no token
    r_staff = await client.post(
        "/api/v1/customer/auth/forgot-password",
        json={"identifier": settings.first_superuser_email},
    )
    assert r_staff.status_code == 200
    assert r_staff.json() == r_unknown.json()
    assert captured.sent == []

    # Valid customer by phone -> identical generic 200 + sends reset email (bn default)
    r_first = await client.post(
        "/api/v1/customer/auth/forgot-password",
        json={"identifier": phone},
    )
    assert r_first.status_code == 200
    assert r_first.json() == r_unknown.json()
    assert len(captured.sent) == 1
    first_email = captured.sent[0]
    assert first_email["template"] == "password_reset"
    assert first_email["to_email"] == email
    assert "পাসওয়ার্ড রিসেট" in first_email["rendered"].subject
    first_token = _extract_token(first_email["context"]["reset_url"])

    # Verify >= 32 random bytes entropy
    padded = first_token + "=" * (-len(first_token) % 4)
    assert len(base64.urlsafe_b64decode(padded)) >= 32

    # Verify raw token is NOT in DB, only its SHA-256 hash
    user = await db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    tokens_in_db = (
        await db_session.scalars(
            select(UserAuthToken).where(
                UserAuthToken.user_id == user.id,
                UserAuthToken.purpose == AuthTokenPurpose.PASSWORD_RESET.value,
            )
        )
    ).all()
    assert len(tokens_in_db) == 1
    assert tokens_in_db[0].token_hash != first_token
    assert tokens_in_db[0].token_hash == auth_token_service.hash_token(first_token)

    # Request a second reset -> invalidates the first token
    r_second = await client.post(
        "/api/v1/customer/auth/forgot-password",
        json={"identifier": email},
    )
    assert r_second.status_code == 200
    assert len(captured.sent) == 2
    second_token = _extract_token(captured.sent[1]["context"]["reset_url"])
    assert second_token != first_token

    # First token is now invalid; second token is valid
    v1 = await client.get(
        "/api/v1/customer/auth/reset-password/validate", params={"token": first_token}
    )
    assert v1.status_code == 200 and v1.json()["valid"] is False
    v2 = await client.get(
        "/api/v1/customer/auth/reset-password/validate", params={"token": second_token}
    )
    assert v2.status_code == 200 and v2.json()["valid"] is True

    # Reset password with second token -> succeeds, revokes sessions, sends password_changed
    captured.sent.clear()
    reset_res = await client.post(
        "/api/v1/customer/auth/reset-password",
        json={"token": second_token, "new_password": new_pw},
    )
    assert reset_res.status_code == 200, reset_res.text
    assert len(captured.sent) == 1
    assert captured.sent[0]["template"] == "password_changed"
    assert captured.sent[0]["to_email"] == email

    # Single use: replaying second token fails with 422
    replay = await client.post(
        "/api/v1/customer/auth/reset-password",
        json={"token": second_token, "new_password": "AnotherPw99!"},
    )
    assert replay.status_code == 422
    assert replay.json()["error"]["code"] == "invalid_or_expired_token"

    # Old access token AND old refresh token are both revoked!
    prof_old = await client.get(
        "/api/v1/customer/profile",
        headers={"Authorization": f"Bearer {old_access}"},
    )
    assert prof_old.status_code == 401
    ref_old = await client.post(
        "/api/v1/customer/auth/refresh",
        json={"refresh_token": old_refresh},
    )
    assert ref_old.status_code == 401

    # Old password fails; new password logs in cleanly
    bad_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": old_pw},
    )
    assert bad_login.status_code == 401
    good_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": new_pw},
    )
    assert good_login.status_code == 200


# ---------------------------------------------------------------------------
# 4. Token expiry & Turnstile enforcement & rate-limit key / enforcement
# ---------------------------------------------------------------------------


async def test_expired_token_and_turnstile_and_rate_limits(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedEmail()
    captured.install(monkeypatch)

    phone = f"019{uuid.uuid4().int % 100_000_000:08d}"
    email = f"exp-{uuid.uuid4().hex[:8]}@example.com"
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={"full_name": "Expiry User", "phone": phone, "email": email, "password": "Password1!"},
    )
    assert reg.status_code == 201
    captured.sent.clear()

    # Issue reset token then backdate expires_at in DB
    r = await client.post(
        "/api/v1/customer/auth/forgot-password",
        json={"identifier": email},
    )
    assert r.status_code == 200
    raw_token = _extract_token(captured.sent[0]["context"]["reset_url"])
    token_row = await db_session.scalar(
        select(UserAuthToken).where(
            UserAuthToken.token_hash == auth_token_service.hash_token(raw_token)
        )
    )
    assert token_row is not None
    token_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    val = await client.get(
        "/api/v1/customer/auth/reset-password/validate", params={"token": raw_token}
    )
    assert val.status_code == 200 and val.json()["valid"] is False

    res = await client.post(
        "/api/v1/customer/auth/reset-password",
        json={"token": raw_token, "new_password": "NewPassword9!"},
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "invalid_or_expired_token"

    # Turnstile enforced when TURNSTILE_SECRET_KEY is configured
    monkeypatch.setattr(settings, "turnstile_secret_key", "dummy-turnstile-secret")
    blocked = await client.post(
        "/api/v1/customer/auth/forgot-password",
        json={"identifier": email},
    )
    assert blocked.status_code == 400
    assert blocked.json()["error"]["code"] == turnstile.TurnstileFailed.code
    monkeypatch.setattr(settings, "turnstile_secret_key", "")

    # Identifier rate-limit key normalizes +88017... and 017... to identical bucket
    class _FakeReq:
        def __init__(self, body: bytes) -> None:
            self._body = body
            self.headers: dict[str, str] = {}
            self.client = None

    k1 = password_reset_identifier_key(_FakeReq(b'{"identifier": "+8801712345678"}'))  # type: ignore[arg-type]
    k2 = password_reset_identifier_key(_FakeReq(b'{"identifier": "01712345678"}'))  # type: ignore[arg-type]
    assert k1 == k2 == "password-reset-ident:01712345678"

    # Verify SlowAPI limiter actually triggers 429 when enabled (per-identifier limit 3/hour)
    limiter.enabled = True
    try:
        unique_ident = f"rl-{uuid.uuid4().hex[:8]}@example.com"
        statuses = []
        for _ in range(4):
            resp = await client.post(
                "/api/v1/customer/auth/forgot-password",
                json={"identifier": unique_ident},
            )
            statuses.append(resp.status_code)
        assert statuses[:3] == [200, 200, 200]
        assert statuses[3] == 429
    finally:
        limiter.enabled = False


# ---------------------------------------------------------------------------
# 5. Email verification flow & email required for dropshipper applications
# ---------------------------------------------------------------------------


async def test_email_verification_and_dropshipper_email_requirement(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedEmail()
    captured.install(monkeypatch)

    # Ensure dropshipping program is enabled
    ds = await db_session.scalar(select(DropshippingSettings).limit(1))
    if ds is None:
        ds = DropshippingSettings(enabled=True)
        db_session.add(ds)
    else:
        ds.enabled = True
    await db_session.commit()

    # Register customer WITHOUT email
    phone = f"016{uuid.uuid4().int % 100_000_000:08d}"
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={"full_name": "No Email Partner", "phone": phone, "password": "Password1!"},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    assert captured.sent == []

    # Sending verification without email -> 422 email_required
    send_no_email = await client.post("/api/v1/customer/email/send-verification", headers=headers)
    assert send_no_email.status_code == 422
    assert send_no_email.json()["error"]["code"] == "email_required"

    # Dropshipper apply without email on account OR payload -> 422 email_required_for_dropshipper
    apply_base = {
        "shop_name": f"Shop {uuid.uuid4().hex[:5]}",
        "shop_phone": phone,
        "payout_method": "bkash",
        "payout_account_number": phone,
        "policy_accepted": True,
    }
    apply_fail = await client.post("/api/v1/dropshipper/apply", headers=headers, json=apply_base)
    assert apply_fail.status_code == 422
    assert apply_fail.json()["error"]["code"] == "email_required_for_dropshipper"

    # Supplying email in dropshipper apply succeeds and persists user.email
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    partner_email = f"partner-{uuid.uuid4().hex[:8]}@example.com"
    apply_ok = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={**apply_base, "nid_number": "1234567890", **nid_tokens, "email": partner_email},
    )
    assert apply_ok.status_code == 201, apply_ok.text

    # Profile now shows email (unverified)
    prof = await client.get("/api/v1/customer/profile", headers=headers)
    assert prof.status_code == 200
    assert prof.json()["email"] == partner_email
    assert prof.json()["email_verified_at"] is None

    # Request email verification -> sends link, verify succeeds once
    send_ok = await client.post("/api/v1/customer/email/send-verification", headers=headers)
    assert send_ok.status_code == 200
    assert send_ok.json()["sent"] is True
    assert len(captured.sent) == 1
    verify_token = _extract_token(captured.sent[0]["context"]["verify_url"])

    verify_ok = await client.post(
        "/api/v1/customer/auth/verify-email", json={"token": verify_token}
    )
    assert verify_ok.status_code == 200

    # Replaying verify token fails (single use)
    verify_replay = await client.post(
        "/api/v1/customer/auth/verify-email", json={"token": verify_token}
    )
    assert verify_replay.status_code == 422

    # Profile now shows email_verified_at set; re-requesting returns already_verified=True
    prof2 = await client.get("/api/v1/customer/profile", headers=headers)
    assert prof2.json()["email_verified_at"] is not None
    send_again = await client.post("/api/v1/customer/email/send-verification", headers=headers)
    assert send_again.status_code == 200
    assert send_again.json()["already_verified"] is True

    # Changing email resets email_verified_at to None
    new_email = f"changed-{uuid.uuid4().hex[:8]}@example.com"
    upd = await client.patch("/api/v1/customer/profile", headers=headers, json={"email": new_email})
    assert upd.status_code == 200
    assert upd.json()["email"] == new_email
    assert upd.json()["email_verified_at"] is None
