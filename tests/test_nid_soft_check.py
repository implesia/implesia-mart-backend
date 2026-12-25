"""Soft browser NID OCR check stored on dropshipper applications.

OCR runs in the browser. The API stores the result, downgrades an untrusted
``passed``, and shows it only on the admin partner payload.
"""

from __future__ import annotations

import importlib.util
import io
import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import hash_password
from app.models.dropshipping import DropshipperProfile
from app.models.user import User, UserRole
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = BACKEND_ROOT / "alembic" / "versions" / "0153_dropshipper_nid_check.py"

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)
_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
_WEBP = b"RIFF\x18\x00\x00\x00WEBPVP8 " + b"\x00" * 8
_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01"
    b"\x00\x00\x02\x02D\x01\x00;"
)

_NID_10 = "1234567890"
_NID_13 = "1234567890123"
_NID_17 = "12345678901234567"


def _load_0153() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0153_nid_check", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _details(
    nid: str,
    *,
    keyword_match: bool = True,
    number_match: bool = True,
    extracted: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "keywords_found": ["NID", "জাতীয়"],
        "keyword_match": keyword_match,
        "number_match": number_match,
        "extracted_numbers": [nid] if extracted is None else extracted,
        "typed_nid_length": len("".join(ch for ch in nid if ch.isdigit())),
        "engine": "tesseract.js",
        "langs": "eng+ben",
        "confidence": 86.5,
        "checked_at": "2026-12-13T12:00:00Z",
    }


def _apply_body(phone: str, nid: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "shop_name": f"Shop {phone[-4:]}",
        "shop_phone": phone,
        "nid_number": nid,
        "payout_method": "bkash",
        "payout_account_number": phone,
        "policy_accepted": True,
    }
    body.update(extra)
    return body


async def _register(client: AsyncClient, *, phone: str, email: str) -> dict[str, str]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "NID Applicant",
            "phone": phone,
            "email": email,
            "password": TEST_PASSWORD,
        },
    )
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _profile_row(db_session: AsyncSession, profile_id: str) -> DropshipperProfile:
    row = await db_session.get(DropshipperProfile, uuid.UUID(profile_id))
    assert row is not None
    return row


def test_0153_is_additive_and_does_not_backfill(tmp_path: Path) -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    ancestors = {r.revision for r in script.walk_revisions(base="base", head=heads[0])}
    assert "0153" in ancestors
    rev = script.get_revision("0153")
    assert rev is not None and rev.down_revision == "0152"

    mig = _load_0153()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'nid_check.sqlite3'}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_profiles ("
                "id VARCHAR(36) PRIMARY KEY, nid_number VARCHAR(40))"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO dropshipper_profiles (id, nid_number) VALUES ('old-row', '1234567890')"
            )
        )
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        cols = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        assert {"nid_check_status", "nid_check_details", "nid_number"} <= cols
        status, nid_number = conn.execute(
            sa.text("SELECT nid_check_status, nid_number FROM dropshipper_profiles")
        ).one()
        assert status is None
        assert nid_number == "1234567890"

        with Operations.context(MigrationContext.configure(conn)):
            mig.downgrade()
        cols_down = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        assert "nid_check_status" not in cols_down
        assert "nid_check_details" not in cols_down
        assert conn.execute(
            sa.text("SELECT nid_number FROM dropshipper_profiles")
        ).scalar_one() == ("1234567890")

        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        cols_again = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        assert {"nid_check_status", "nid_check_details"} <= cols_again


async def test_passed_check_is_stored_and_admin_detail_includes_it(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers: dict[str, str],
) -> None:
    headers = await _register(client, phone="01788000001", email="nid-pass@example.com")
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json=_apply_body(
            "01788000001",
            "1234 5678 90",
            nid_check_status="passed",
            nid_check_details=_details(_NID_10),
            **nid_tokens,
        ),
    )
    assert applied.status_code == 201, applied.text
    body = applied.json()
    assert "nid_check_status" not in body
    assert "nid_check_details" not in body

    me = await client.get("/api/v1/dropshipper/me", headers=headers)
    assert me.status_code == 200
    assert "nid_check_status" not in me.json()["profile"]

    row = await _profile_row(db_session, body["id"])
    assert row.nid_check_status == "passed"
    assert row.nid_number_normalized == _NID_10
    assert row.nid_check_details is not None
    assert row.nid_check_details["number_match"] is True
    assert row.nid_check_details["extracted_numbers"] == [_NID_10]
    assert row.nid_check_details["engine"] == "tesseract.js"

    detail = await client.get(
        f"/api/v1/admin/dropshipping/partners/{body['id']}",
        headers=auth_headers,
    )
    assert detail.status_code == 200, detail.text
    admin = detail.json()
    assert admin["nid_check_status"] == "passed"
    assert admin["nid_check_details"]["keyword_match"] is True
    assert admin["nid_check_details"]["number_match"] is True
    assert admin["nid_check_details"]["langs"] == "eng+ben"
    assert admin["nid_check_details"]["confidence"] == 86.5
    assert admin["nid_check_details"]["checked_at"].startswith("2026-12-13T12:00:00")

    listed = await client.get(
        "/api/v1/admin/dropshipping/partners",
        headers=auth_headers,
        params={"q": "01788000001"},
    )
    assert listed.status_code == 200
    assert listed.json()["items"][0]["nid_check_status"] == "passed"


@pytest.mark.parametrize(
    ("status", "details", "nid"),
    [
        ("passed", None, _NID_10),
        ("passed", _details(_NID_10, number_match=False), _NID_10),
        ("passed", _details(_NID_10, keyword_match=False), _NID_10),
        ("passed", _details(_NID_10, extracted=["9999999999"]), _NID_10),
    ],
)
async def test_spoofed_passed_is_downgraded(
    client: AsyncClient,
    db_session: AsyncSession,
    status: str,
    details: dict[str, Any] | None,
    nid: str,
) -> None:
    phone = f"01788{uuid.uuid4().int % 1_000_000:06d}"
    email = f"nid-spoof-{phone}@example.com"
    headers = await _register(client, phone=phone, email=email)
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    extra: dict[str, Any] = {"nid_check_status": status, **nid_tokens}
    if details is not None:
        extra["nid_check_details"] = details
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json=_apply_body(phone, nid, **extra),
    )
    assert applied.status_code == 201, applied.text
    row = await _profile_row(db_session, applied.json()["id"])
    assert row.nid_check_status == "needs_review"


async def test_missing_check_data_stores_needs_review_and_old_rows_stay_null(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers: dict[str, str],
) -> None:
    headers = await _register(client, phone="01788000020", email="nid-old-client@example.com")
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json=_apply_body("01788000020", _NID_10, **nid_tokens),
    )
    assert applied.status_code == 201, applied.text
    row = await _profile_row(db_session, applied.json()["id"])
    assert row.nid_check_status == "needs_review"
    assert row.nid_check_details is None

    legacy_user = User(
        email="legacy-nid@example.com",
        full_name="Legacy Partner",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER,
        is_active=True,
        phone="01788000021",
    )
    db_session.add(legacy_user)
    await db_session.flush()
    legacy = DropshipperProfile(
        user_id=legacy_user.id,
        shop_slug="legacy-nid-shop",
        shop_name="Legacy Shop",
        shop_phone="01788000021",
        status="pending",
        payout_method="bkash",
        payout_account_number="01788000021",
        payout_account_name="Legacy",
        nid_number=_NID_10,
    )
    db_session.add(legacy)
    await db_session.commit()

    detail = await client.get(
        f"/api/v1/admin/dropshipping/partners/{legacy.id}",
        headers=auth_headers,
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["nid_check_status"] is None
    assert detail.json()["nid_check_details"] is None


@pytest.mark.parametrize("nid", [_NID_10, _NID_13, _NID_17, "1234-5678-9012-3"])
async def test_valid_nid_lengths_are_accepted(client: AsyncClient, nid: str) -> None:
    phone = f"01789{uuid.uuid4().int % 1_000_000:06d}"
    headers = await _register(client, phone=phone, email=f"nid-ok-{phone}@example.com")
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json=_apply_body(phone, nid, **nid_tokens),
    )
    assert applied.status_code == 201, applied.text


@pytest.mark.parametrize(
    "nid", ["12345", "123456789", "12345678901", "123456789012", "abc", "12a4567890"]
)
async def test_invalid_nid_is_422_in_bangla_and_english(
    client: AsyncClient,
    nid: str,
) -> None:
    headers = await _register(client, phone="01788000030", email="nid-bad@example.com")
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json=_apply_body("01788000030", nid),
    )
    assert applied.status_code == 422
    error = applied.json()["error"]
    assert error["code"] == "validation_error"
    assert "NID number must be 10, 13, or 17 digits" in error["message"]
    assert "এনআইডি" in error["message_bn"]


async def test_invalid_nid_does_not_create_profile(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _register(client, phone="01788000031", email="nid-no-row@example.com")
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    bad = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json=_apply_body("01788000031", "12345", **nid_tokens),
    )
    assert bad.status_code == 422
    user_id = await db_session.scalar(select(User.id).where(User.email == "nid-no-row@example.com"))
    assert user_id is not None
    profile = await db_session.scalar(
        select(DropshipperProfile.id).where(DropshipperProfile.user_id == user_id)
    )
    assert profile is None

    ok = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json=_apply_body("01788000031", _NID_17, **nid_tokens),
    )
    assert ok.status_code == 201, ok.text


def _configure_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media_dir = tmp_path / "public_media"
    private_dir = tmp_path / "private_kyc"
    media_dir.mkdir()
    private_dir.mkdir()
    monkeypatch.setattr(settings, "media_root", media_dir)
    monkeypatch.setattr(settings, "private_media_root", private_dir)
    monkeypatch.setattr(settings, "s3_private_bucket", "")
    monkeypatch.setattr(settings, "s3_bucket", "")
    monkeypatch.setattr(settings, "environment", "test")


async def test_nid_upload_allows_jpeg_png_webp_and_rejects_type_and_size(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert settings.max_kyc_image_bytes == 5 * 1024 * 1024
    _configure_storage(monkeypatch, tmp_path)
    headers = await _register(client, phone="01788000040", email="nid-upload@example.com")

    async def upload(name: str, data: bytes, content_type: str) -> Any:
        return await client.post(
            "/api/v1/dropshipper/profile/upload",
            headers=headers,
            files={"file": (name, io.BytesIO(data), content_type)},
            data={"field": "nid_front"},
        )

    png = await upload("front.png", _PNG, "image/png")
    assert png.status_code == 200, png.text
    jpeg = await upload("front.jpg", _JPEG, "image/jpeg")
    assert jpeg.status_code == 200, jpeg.text
    jpg_alias = await upload("front.jpeg", _JPEG, "image/jpg")
    assert jpg_alias.status_code == 200, jpg_alias.text
    webp = await upload("front.webp", _WEBP, "image/webp")
    assert webp.status_code == 200, webp.text

    gif = await upload("anim.gif", _GIF, "image/gif")
    assert gif.status_code == 422
    assert gif.json()["error"]["code"] == "invalid_kyc_file_type"

    mismatch = await upload("front.png", _PNG, "image/jpeg")
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "invalid_kyc_file_type"

    octet = await upload("front.png", _PNG, "application/octet-stream")
    assert octet.status_code == 422
    assert octet.json()["error"]["code"] == "invalid_kyc_file_type"

    monkeypatch.setattr(settings, "max_kyc_image_bytes", len(_PNG) - 1)
    too_big = await upload("front.png", _PNG, "image/png")
    assert too_big.status_code == 422
    assert too_big.json()["error"]["code"] == "kyc_file_too_large"
    assert "এনআইডি" in too_big.json()["error"]["message_bn"]
