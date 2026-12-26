"""Phase 0B tests: Private KYC (NID) storage, signed URL expiry, owner-only
access, upload guards, migration 0125, and dry-run/apply migration script."""

from __future__ import annotations

import importlib.util
import io
import time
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
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.dropshipping import DropshipperProfile
from app.services import image_storage, private_kyc_storage
from scripts.migrate_public_nid_to_private import migrate_public_nids
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0125_PATH = BACKEND_ROOT / "alembic" / "versions" / "0125_dropshipper_private_kyc_keys.py"

# Minimal valid 1x1 PNG bytes
_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)
_MINIMAL_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01"
    b"\x00\x00\x02\x02D\x01\x00;"
)


def _load_0125() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0125_kyc", MIGRATION_0125_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _register_user(
    client: AsyncClient,
    *,
    phone: str,
    email: str,
    full_name: str = "Applicant One",
) -> dict[str, str]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": full_name,
            "phone": phone,
            "email": email,
            "password": TEST_PASSWORD,
        },
    )
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _configure_tmp_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    media_dir = tmp_path / "public_media"
    private_dir = tmp_path / "private_kyc"
    media_dir.mkdir(parents=True, exist_ok=True)
    private_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "media_root", media_dir)
    monkeypatch.setattr(settings, "private_media_root", private_dir)
    monkeypatch.setattr(settings, "s3_private_bucket", "")
    monkeypatch.setattr(settings, "s3_bucket", "")
    monkeypatch.setattr(settings, "environment", "test")
    return media_dir, private_dir


# ---------------------------------------------------------------------------
# 1. Migration 0125: additive-only upgrade & downgrade on empty & populated DB
# ---------------------------------------------------------------------------


def test_alembic_0125_single_head_and_upgrade_downgrade(tmp_path: Path) -> None:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert len(heads) == 1
    ancestors = {rev.revision for rev in script.walk_revisions(base="base", head=heads[0])}
    assert "0125" in ancestors
    rev = script.get_revision("0125")
    assert rev is not None and rev.down_revision == "0124"

    mod = _load_0125()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig0125.sqlite3'}")

    # Empty table upgrade -> downgrade -> upgrade
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_profiles ("
                "id VARCHAR(36) PRIMARY KEY, "
                "nid_front_url VARCHAR(500), "
                "nid_back_url VARCHAR(500))"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
        cols = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        assert {"nid_front_key", "nid_back_key", "nid_front_url", "nid_back_url"} <= cols

        with Operations.context(ctx):
            mod.downgrade()
        cols_down = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_profiles")}
        assert "nid_front_key" not in cols_down
        assert "nid_back_key" not in cols_down
        assert {"nid_front_url", "nid_back_url"} <= cols_down

        # Populated DB: existing row survives upgrade and downgrade intact
        conn.execute(
            sa.text(
                "INSERT INTO dropshipper_profiles (id, nid_front_url, nid_back_url) "
                "VALUES ('p1', '/media/dropshippers/old-front.png', "
                "'/media/dropshippers/old-back.png')"
            )
        )
        with Operations.context(ctx):
            mod.upgrade()
        row = conn.execute(
            sa.text(
                "SELECT id, nid_front_url, nid_back_url, nid_front_key, nid_back_key "
                "FROM dropshipper_profiles WHERE id = 'p1'"
            )
        ).fetchone()
        assert row == (
            "p1",
            "/media/dropshippers/old-front.png",
            "/media/dropshippers/old-back.png",
            None,
            None,
        )


# ---------------------------------------------------------------------------
# 2. Private storage upload, apply, zero public URLs, signed URLs & expiry
# ---------------------------------------------------------------------------


async def test_nid_goes_to_private_storage_only_and_never_exposes_public_url_or_raw_key(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media_dir, private_dir = _configure_tmp_storage(monkeypatch, tmp_path)
    headers = await _register_user(client, phone="01744000001", email="kyc-user1@example.com")

    up_front = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("front.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_front"},
    )
    assert up_front.status_code == 200, up_front.text
    uf = up_front.json()
    assert uf["field"] == "nid_front"
    assert uf["url"] is None
    assert uf["upload_token"]
    assert uf["preview_url"]
    assert "/media/" not in uf["preview_url"]
    assert "kyc/" not in uf["upload_token"]  # opaque signed token, not raw key

    up_back = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("back.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_back"},
    )
    assert up_back.status_code == 200, up_back.text
    ub = up_back.json()

    # Public media folder must remain completely empty; files live only under private_dir
    assert list(media_dir.rglob("*")) == []
    private_files = [p for p in private_dir.rglob("*") if p.is_file()]
    assert len(private_files) == 2

    # Submitting legacy public nid_front_url on apply is rejected (extra="forbid")
    bad_apply = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": "Safe Shop",
            "shop_phone": "01744000001",
            "nid_front_url": "/media/dropshippers/leak.png",
            "payout_method": "bkash",
            "payout_account_number": "01744000001",
            "policy_accepted": True,
        },
    )
    assert bad_apply.status_code == 422

    # Valid apply with signed upload tokens stores private keys only
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": "Safe Shop",
            "shop_phone": "01744000001",
            "nid_number": "9988776655",
            "nid_front_token": uf["upload_token"],
            "nid_back_token": ub["upload_token"],
            "payout_method": "bkash",
            "payout_account_number": "01744000001",
            "policy_accepted": True,
        },
    )
    assert applied.status_code == 201, applied.text
    ap = applied.json()
    assert ap["has_nid_front"] is True
    assert ap["has_nid_back"] is True
    assert "nid_front_url" not in ap
    assert "nid_back_url" not in ap
    assert "nid_front_key" not in ap
    assert "nid_back_key" not in ap

    profile_id = uuid.UUID(ap["id"])
    row = await db_session.get(DropshipperProfile, profile_id)
    assert row is not None
    assert row.nid_front_url is None
    assert row.nid_back_url is None
    assert row.nid_front_key is not None and row.nid_front_key.startswith("kyc/")
    assert row.nid_back_key is not None and row.nid_back_key.startswith("kyc/")

    # Admin partner detail & list NEVER expose public NID URLs or raw keys
    admin_detail = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_id}",
        headers=auth_headers,
    )
    assert admin_detail.status_code == 200
    ad = admin_detail.json()
    assert ad["has_nid_front"] is True
    assert ad["has_nid_back"] is True
    assert "nid_front_url" not in ad
    assert "nid_back_url" not in ad
    assert "nid_front_key" not in ad
    assert "nid_back_key" not in ad

    # Admin fetches short-lived signed URLs (<= 600s) and can download bytes
    admin_nids = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/nid-urls",
        headers=auth_headers,
    )
    assert admin_nids.status_code == 200, admin_nids.text
    an = admin_nids.json()
    assert 30 <= an["expires_in_seconds"] <= 600
    assert an["nid_front_url"] and "/media/" not in an["nid_front_url"]
    assert an["nid_back_url"] and "/media/" not in an["nid_back_url"]

    dl = await client.get(an["nid_front_url"])
    assert dl.status_code == 200
    assert dl.content == _MINIMAL_PNG
    assert dl.headers.get("cache-control") == "private, no-store"


async def test_signed_url_expiry_and_ttl_ceiling_enforced(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_tmp_storage(monkeypatch, tmp_path)
    uid = uuid.uuid4()
    key = private_kyc_storage.store_kyc_image(_MINIMAL_PNG, user_id=uid, side="nid_front")

    # Requesting TTL > 600s is strictly clamped to 600s (10 minutes max)
    url, _exp, ttl = private_kyc_storage.create_signed_url(key, expires_in=9999)
    assert ttl == 600

    # Valid before expiry
    ok_res = await client.get(url)
    assert ok_res.status_code == 200
    assert ok_res.content == _MINIMAL_PNG

    # Expired signed link is refused (403)
    future = time.time() + 605
    monkeypatch.setattr(private_kyc_storage.time, "time", lambda: future)
    expired_res = await client.get(url)
    assert expired_res.status_code == 403
    assert expired_res.json()["error"]["code"] == "kyc_link_expired"

    # Tampered token is refused (403)
    tampered = await client.get(f"{url}tampered")
    assert tampered.status_code == 403


async def test_owner_only_access_and_cross_user_token_isolation(
    client: AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_tmp_storage(monkeypatch, tmp_path)
    user_a = await _register_user(client, phone="01744000010", email="kyc-a@example.com")
    user_b = await _register_user(client, phone="01744000011", email="kyc-b@example.com")

    up_a = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=user_a,
        files={"file": ("front.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_front"},
    )
    assert up_a.status_code == 200
    token_a = up_a.json()["upload_token"]

    # User B CANNOT attach User A's NID upload token to User B's application
    hijack = await client.post(
        "/api/v1/dropshipper/apply",
        headers=user_b,
        json={
            "shop_name": "Hijack Shop",
            "shop_phone": "01744000011",
            "nid_number": "1234567890",
            "nid_front_token": token_a,
            "payout_method": "bkash",
            "payout_account_number": "01744000011",
            "policy_accepted": True,
        },
    )
    assert hijack.status_code == 422
    assert hijack.json()["error"]["code"] == "invalid_kyc_token"

    # User A applies cleanly
    up_back_a = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=user_a,
        files={"file": ("back.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_back"},
    )
    assert up_back_a.status_code == 200
    ap_a = await client.post(
        "/api/v1/dropshipper/apply",
        headers=user_a,
        json={
            "shop_name": "Owner A Shop",
            "shop_phone": "01744000010",
            "nid_number": "1234567890",
            "nid_front_token": token_a,
            "nid_back_token": up_back_a.json()["upload_token"],
            "payout_method": "bkash",
            "payout_account_number": "01744000010",
            "policy_accepted": True,
        },
    )
    assert ap_a.status_code == 201
    profile_a_id = ap_a.json()["id"]

    # User A can fetch ONLY their own signed NID URLs
    mine_a = await client.get("/api/v1/dropshipper/me/nid-urls", headers=user_a)
    assert mine_a.status_code == 200
    assert mine_a.json()["profile_id"] == profile_a_id
    assert mine_a.json()["nid_front_url"] is not None

    # User B cannot call admin endpoint for User A (403) and has no profile on /me/nid-urls (404)
    forbidden = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_a_id}/nid-urls",
        headers=user_b,
    )
    assert forbidden.status_code == 403
    unauth = await client.get(f"/api/v1/admin/dropshipping/partners/{profile_a_id}/nid-urls")
    assert unauth.status_code == 401
    mine_b = await client.get("/api/v1/dropshipper/me/nid-urls", headers=user_b)
    assert mine_b.status_code == 404

    # Admin with dropshipping permission CAN fetch User A's signed NID URLs
    admin_ok = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_a_id}/nid-urls",
        headers=auth_headers,
    )
    assert admin_ok.status_code == 200
    assert admin_ok.json()["nid_front_url"] is not None


# ---------------------------------------------------------------------------
# 3. Upload guards: apply/re-apply only, logo guard, type/size, prod fail-closed
# ---------------------------------------------------------------------------


async def test_upload_guards_status_type_size_and_production_refusal(
    client: AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_tmp_storage(monkeypatch, tmp_path)
    headers = await _register_user(client, phone="01744000020", email="kyc-guard@example.com")

    # Reject disallowed file types (GIF / SVG / text)
    gif_res = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("anim.gif", io.BytesIO(_MINIMAL_GIF), "image/gif")},
        data={"field": "nid_front"},
    )
    assert gif_res.status_code == 422
    assert gif_res.json()["error"]["code"] == "invalid_kyc_file_type"

    svg_res = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("x.svg", io.BytesIO(b"<svg></svg>"), "image/svg+xml")},
        data={"field": "nid_front"},
    )
    assert svg_res.status_code == 422

    # Enforce max size limit
    monkeypatch.setattr(settings, "max_kyc_image_bytes", 32)
    too_big = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("big.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_front"},
    )
    assert too_big.status_code == 422
    assert too_big.json()["error"]["code"] == "kyc_file_too_large"
    monkeypatch.setattr(settings, "max_kyc_image_bytes", 5 * 1024 * 1024)

    # Production without S3_PRIVATE_BUCKET refuses NID uploads (503)
    monkeypatch.setattr(settings, "environment", "production")
    prod_refused = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("front.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_front"},
    )
    assert prod_refused.status_code == 503
    assert prod_refused.json()["error"]["code"] == "kyc_storage_not_configured"
    monkeypatch.setattr(settings, "environment", "test")

    # Apply -> while PENDING, further NID uploads are blocked (403)
    from tests.helpers_kyc import upload_test_nid_tokens

    guard_nid = await upload_test_nid_tokens(client, headers)
    ap = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": "Guard Shop",
            "shop_phone": "01744000020",
            "nid_number": "1234567890",
            **guard_nid,
            "payout_method": "bkash",
            "payout_account_number": "01744000020",
            "policy_accepted": True,
        },
    )
    assert ap.status_code == 201
    profile_id = ap.json()["id"]

    blocked_pending = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("front.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_front"},
    )
    assert blocked_pending.status_code == 403
    assert blocked_pending.json()["error"]["code"] == "nid_upload_not_allowed"

    # Reject -> re-apply allowed: NID upload succeeds again
    rej = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/reject",
        headers=auth_headers,
        json={"reason": "Blurry NID"},
    )
    assert rej.status_code == 200
    reapply_up = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("front2.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_front"},
    )
    assert reapply_up.status_code == 200

    # Re-apply -> Approve -> NID upload blocked (403), shop_logo still allowed (200)
    reap = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": "Guard Shop",
            "shop_phone": "01744000020",
            "nid_number": "1234567890",
            "nid_front_token": reapply_up.json()["upload_token"],
            "payout_method": "bkash",
            "payout_account_number": "01744000020",
            "policy_accepted": True,
        },
    )
    assert reap.status_code == 201
    appr = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/approve",
        headers=auth_headers,
    )
    assert appr.status_code == 200

    blocked_approved_nid = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("front3.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "nid_front"},
    )
    assert blocked_approved_nid.status_code == 403

    logo_ok = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("logo.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "shop_logo"},
    )
    assert logo_ok.status_code == 200
    assert logo_ok.json()["url"].startswith("/media/dropshippers/")

    # Suspend -> even shop_logo upload is blocked (403)
    susp = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/suspend",
        headers=auth_headers,
        json={"reason": "Policy"},
    )
    assert susp.status_code == 200
    logo_blocked_suspended = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=headers,
        files={"file": ("logo2.png", io.BytesIO(_MINIMAL_PNG), "image/png")},
        data={"field": "shop_logo"},
    )
    assert logo_blocked_suspended.status_code == 403


# ---------------------------------------------------------------------------
# 4. Migration script: dry-run by default, verified copy on --apply, keeps originals
# ---------------------------------------------------------------------------


async def test_migration_script_dry_run_and_apply_preserves_public_originals(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media_dir, private_dir = _configure_tmp_storage(monkeypatch, tmp_path)
    headers = await _register_user(client, phone="01744000030", email="kyc-legacy@example.com")
    from tests.helpers_kyc import upload_test_nid_tokens

    legacy_nid = await upload_test_nid_tokens(client, headers)
    ap = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": "Legacy Partner",
            "shop_phone": "01744000030",
            "nid_number": "1234567890",
            **legacy_nid,
            "payout_method": "bkash",
            "payout_account_number": "01744000030",
            "policy_accepted": True,
        },
    )
    assert ap.status_code == 201
    profile_id = uuid.UUID(ap.json()["id"])

    # Simulate legacy public NID files stored in /media/dropshippers/*
    legacy_front_url = image_storage.store_image(_MINIMAL_PNG, folder="dropshippers")
    legacy_back_url = image_storage.store_image(_MINIMAL_PNG, folder="dropshippers")
    profile = await db_session.get(DropshipperProfile, profile_id)
    assert profile is not None
    profile.nid_front_key = None
    profile.nid_back_key = None
    for f in list(private_dir.rglob("*")):
        if f.is_file():
            f.unlink()
    profile.nid_front_url = legacy_front_url
    profile.nid_back_url = legacy_back_url
    await db_session.commit()

    # Before migration: admin API NEVER returns public URLs, signals legacy_unmigrated
    before = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/nid-urls",
        headers=auth_headers,
    )
    assert before.status_code == 200
    assert before.json()["nid_front_url"] is None
    assert before.json()["has_legacy_unmigrated_nid"] is True

    # 1. Dry-run: reports 2 files, writes nothing to private_dir or DB
    dry = await migrate_public_nids(db_session, apply=False)
    assert dry.mode == "dry_run"
    assert dry.scanned_profiles == 1
    assert len(dry.migrated) == 2
    assert len(dry.failed) == 0
    assert len(dry.public_originals_for_later_deletion) == 2
    assert [p for p in private_dir.rglob("*") if p.is_file()] == []
    await db_session.refresh(profile)
    assert profile.nid_front_key is None
    assert profile.nid_back_key is None

    # 2. Apply: copies, verifies each copy, sets keys, NEVER deletes public originals
    applied = await migrate_public_nids(db_session, apply=True)
    assert applied.mode == "apply"
    assert len(applied.migrated) == 2
    assert all(item.verified for item in applied.migrated)
    assert len(applied.failed) == 0
    assert len(applied.public_originals_for_later_deletion) == 2

    # Public originals still exist on disk (not deleted!)
    front_disk = media_dir / legacy_front_url.removeprefix("/media/")
    back_disk = media_dir / legacy_back_url.removeprefix("/media/")
    assert front_disk.is_file()
    assert back_disk.is_file()

    # DB keys are set and legacy columns stay intact
    refreshed = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.id == profile_id)
    )
    assert refreshed is not None
    assert refreshed.nid_front_key is not None
    assert refreshed.nid_back_key is not None
    assert refreshed.nid_front_url == legacy_front_url
    assert refreshed.nid_back_url == legacy_back_url

    # 3. Idempotent re-run: nothing left to migrate
    rerun = await migrate_public_nids(db_session, apply=True)
    assert rerun.scanned_profiles == 0
    assert rerun.migrated == []

    # 4. Admin can now view migrated NIDs via short-lived signed URLs
    after = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/nid-urls",
        headers=auth_headers,
    )
    assert after.status_code == 200
    assert after.json()["nid_front_url"] is not None
    assert after.json()["nid_back_url"] is not None
    assert after.json()["has_legacy_unmigrated_nid"] is False
    dl = await client.get(after.json()["nid_front_url"])
    assert dl.status_code == 200
    assert dl.content == _MINIMAL_PNG


def test_r2_private_storage_upload_verify_and_presign(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Private R2 path writes to S3_PRIVATE_BUCKET, verifies via head_object, and caps TTL."""
    calls: dict[str, Any] = {}

    class _FakeS3Client:
        def put_object(self, **kwargs: Any) -> None:
            calls["put"] = kwargs

        def head_object(self, **kwargs: Any) -> dict[str, Any]:
            calls["head"] = kwargs
            return {"ContentLength": len(_MINIMAL_PNG)}

        def generate_presigned_url(
            self,
            client_method: str,
            *,
            Params: dict[str, Any],  # noqa: N803
            ExpiresIn: int,  # noqa: N803
        ) -> str:
            calls["presign"] = {
                "method": client_method,
                "params": Params,
                "expires_in": ExpiresIn,
            }
            return f"https://private-r2.example/{Params['Key']}?X-Amz-Expires={ExpiresIn}"

    monkeypatch.setattr(settings, "s3_private_bucket", "implesia-kyc-private")
    monkeypatch.setattr(settings, "s3_bucket", "implesia-public-media")
    monkeypatch.setattr(settings, "s3_endpoint_url", "https://r2.example.com")
    monkeypatch.setattr(settings, "s3_access_key_id", SecretStr("shared-key"))
    monkeypatch.setattr(settings, "s3_secret_access_key", SecretStr("shared-secret"))
    monkeypatch.setattr(settings, "kyc_s3_endpoint_url", "")
    monkeypatch.setattr(settings, "kyc_s3_access_key_id", SecretStr(""))
    monkeypatch.setattr(settings, "kyc_s3_secret_access_key", SecretStr(""))
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(private_kyc_storage, "_kyc_s3", lambda: _FakeS3Client())

    assert settings.private_object_storage_enabled is True
    assert settings.kyc_s3_effective_endpoint == "https://r2.example.com"

    uid = uuid.uuid4()
    key = private_kyc_storage.store_kyc_image(
        _MINIMAL_PNG,
        user_id=uid,
        side="nid_front",
    )
    assert key.startswith(f"kyc/{uid}/nid_front/")
    assert calls["put"]["Bucket"] == "implesia-kyc-private"
    assert calls["put"]["Key"] == key
    assert calls["put"]["CacheControl"] == "private, no-store"

    assert private_kyc_storage.verify_private_object(key, expected_size=len(_MINIMAL_PNG))
    assert calls["head"] == {"Bucket": "implesia-kyc-private", "Key": key}

    url, _expires_at, ttl = private_kyc_storage.create_signed_url(key, expires_in=3600)
    assert ttl == private_kyc_storage.MAX_SIGNED_URL_TTL_SECONDS == 600
    assert calls["presign"]["method"] == "get_object"
    assert calls["presign"]["params"] == {
        "Bucket": "implesia-kyc-private",
        "Key": key,
    }
    assert calls["presign"]["expires_in"] == 600
    assert url.startswith("https://private-r2.example/")
