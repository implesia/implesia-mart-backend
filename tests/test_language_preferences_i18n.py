"""Per-user language preferences, notification language, and stable error codes."""

from __future__ import annotations

import importlib.util
import inspect
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order, OrderOrigin, OrderSource, OrderStatus
from app.models.user import User
from app.services import notification_service

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = BACKEND_ROOT / "alembic" / "versions" / "0123_user_language_preferences.py"


def _load_0123():
    spec = importlib.util.spec_from_file_location("mig_0123", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_alembic_head_is_0123_chained_to_0122() -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    ancestors = {r.revision for r in script.walk_revisions(base="base", head=heads[0])}
    assert "0123" in ancestors
    rev = script.get_revision("0123")
    assert rev is not None
    assert rev.down_revision == "0122"
    mod = _load_0123()
    assert mod.revision == "0123"
    assert mod.down_revision == "0122"
    source = inspect.getsource(mod.upgrade)
    assert "op.f(" in source
    assert "drop_column" not in source
    assert "drop_table" not in source
    assert "rename_" not in source


def test_0123_upgrade_keeps_existing_rows_and_fresh_table(tmp_path: Path) -> None:
    mod = _load_0123()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig0123.sqlite3'}")
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text("CREATE TABLE users (id CHAR(36) PRIMARY KEY, email VARCHAR(320))")
            )
            conn.execute(
                sa.text("INSERT INTO users (id, email) VALUES ('user-1', 'kept@example.com')")
            )
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod.upgrade()
            cols = {c["name"] for c in sa.inspect(conn).get_columns("users")}
            assert "preferred_language" in cols
            assert "admin_preferred_language" in cols
            row = conn.execute(sa.text("SELECT email, preferred_language FROM users")).one()
            assert row == ("kept@example.com", None)
            conn.execute(
                sa.text("UPDATE users SET preferred_language = 'bn' WHERE id = 'user-1'")
            )
            stored = conn.execute(sa.text("SELECT preferred_language FROM users")).scalar_one()
            assert stored == "bn"

            ctx_down = MigrationContext.configure(conn)
            with Operations.context(ctx_down):
                mod.downgrade()
            cols_after = {c["name"] for c in sa.inspect(conn).get_columns("users")}
            assert "preferred_language" not in cols_after
            kept = conn.execute(sa.text("SELECT email FROM users")).scalar_one()
            assert kept == "kept@example.com"
            conn.execute(sa.text("DROP TABLE users"))
            conn.execute(sa.text("CREATE TABLE users (id CHAR(36) PRIMARY KEY)"))
            ctx_fresh = MigrationContext.configure(conn)
            with Operations.context(ctx_fresh):
                mod.upgrade()
            cols = {c["name"] for c in sa.inspect(conn).get_columns("users")}
            assert {"id", "preferred_language", "admin_preferred_language"} <= cols
            count = conn.execute(sa.text("SELECT COUNT(*) FROM users")).scalar_one()
            assert count == 0
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_admin_and_customer_language_preferences_persist_separately(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    r_get = await client.get("/api/v1/auth/preferences", headers=auth_headers)
    assert r_get.status_code == 200
    assert r_get.json() == {"preferred_language": None, "admin_preferred_language": None}

    r_patch1 = await client.patch(
        "/api/v1/auth/preferences",
        headers=auth_headers,
        json={"admin_preferred_language": "bn"},
    )
    assert r_patch1.status_code == 200
    assert r_patch1.json() == {"preferred_language": None, "admin_preferred_language": "bn"}

    r_patch2 = await client.patch(
        "/api/v1/auth/preferences",
        headers=auth_headers,
        json={"preferred_language": "en"},
    )
    assert r_patch2.status_code == 200
    assert r_patch2.json() == {"preferred_language": "en", "admin_preferred_language": "bn"}

    r_clear = await client.patch(
        "/api/v1/auth/preferences",
        headers=auth_headers,
        json={"admin_preferred_language": None},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["admin_preferred_language"] is None
    assert r_clear.json()["preferred_language"] == "en"

    r_me = await client.get("/api/v1/auth/me", headers=auth_headers)
    assert r_me.status_code == 200
    assert r_me.json()["preferred_language"] == "en"
    assert r_me.json()["admin_preferred_language"] is None

    r_bad = await client.patch(
        "/api/v1/auth/preferences",
        headers=auth_headers,
        json={"admin_preferred_language": "fr"},
    )
    assert r_bad.status_code == 422

    r_empty = await client.patch("/api/v1/auth/preferences", headers=auth_headers, json={})
    assert r_empty.status_code == 422

    r_unknown = await client.patch(
        "/api/v1/auth/preferences",
        headers=auth_headers,
        json={"locale": "bn"},
    )
    assert r_unknown.status_code == 422


@pytest.mark.asyncio
async def test_customer_preference_survives_relogin_and_controls_notifications(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    phone = f"017{uuid.uuid4().int % 100_000_000:08d}"
    password = "CustomerPass123"
    r_reg = await client.post(
        "/api/v1/customer/auth/register",
        json={"full_name": "Nadia Rahman", "phone": phone, "password": password},
    )
    assert r_reg.status_code == 201, r_reg.text
    headers1 = {"Authorization": f"Bearer {r_reg.json()['access_token']}"}

    r_dup = await client.post(
        "/api/v1/customer/auth/register",
        json={"full_name": "Nadia Duplicate", "phone": phone, "password": password},
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["error"]["code"] == "phone_already_registered"

    r_bad_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": "wrong-password"},
    )
    assert r_bad_login.status_code == 401
    assert r_bad_login.json()["error"]["code"] == "invalid_credentials"

    r_prof = await client.get("/api/v1/customer/profile", headers=headers1)
    assert r_prof.status_code == 200
    user_id = uuid.UUID(r_prof.json()["id"])
    assert r_prof.json()["preferred_language"] is None

    order = Order(
        number=f"IM-{uuid.uuid4().hex[:8].upper()}",
        user_id=user_id,
        source=OrderSource.DIRECT.value,
        origin=OrderOrigin.ONLINE.value,
        status=OrderStatus.NEW.value,
        payment_method="cod",
        customer_name="Nadia Rahman",
        phone=phone,
        district="Dhaka",
        area="Banani",
        address="Road 11, Banani",
        delivery_zone="inside",
        subtotal=1000,
        shipping=70,
        total=1070,
    )
    db_session.add(order)
    await db_session.commit()

    notif_bn = await notification_service.create_order_status_notification(
        db_session, order, OrderStatus.CONFIRMED.value
    )
    assert notif_bn is not None
    assert notif_bn.language == "bn"
    assert "কনফার্ম" in notif_bn.title

    ds_notif_bn = await notification_service.create_dropshipper_notification(
        db_session,
        user_id,
        title="Payout Paid: ৳500",
        message="Your payout of ৳500 was sent.",
        title_bn="পেআউট পাঠানো হয়েছে: ৳500",
        message_bn="আপনার ৳500 পেআউট পাঠানো হয়েছে।",
        commit=True,
    )
    assert ds_notif_bn.language == "bn"
    assert "পেআউট" in ds_notif_bn.title

    r_pref = await client.patch(
        "/api/v1/customer/preferences",
        headers=headers1,
        json={"preferred_language": "en"},
    )
    assert r_pref.status_code == 200
    assert r_pref.json()["preferred_language"] == "en"

    r_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": password},
    )
    assert r_login.status_code == 200
    headers2 = {"Authorization": f"Bearer {r_login.json()['access_token']}"}
    r_prof2 = await client.get("/api/v1/customer/profile", headers=headers2)
    assert r_prof2.json()["preferred_language"] == "en"

    user_row = await db_session.get(User, user_id)
    assert user_row is not None
    await db_session.refresh(user_row)
    assert user_row.preferred_language == "en"

    notif_en = await notification_service.create_order_status_notification(
        db_session, order, OrderStatus.SHIPPED.value
    )
    assert notif_en is not None
    assert notif_en.language == "en"
    assert "Shipped" in notif_en.title

    forced = await notification_service.create_order_status_notification(
        db_session, order, OrderStatus.PACKED.value, language="bn"
    )
    assert forced is not None
    assert forced.language == "bn"

    ds_notif_en = await notification_service.create_dropshipper_notification(
        db_session,
        user_id,
        title="Payout Paid: ৳500",
        message="Your payout of ৳500 was sent.",
        title_bn="পেআউট পাঠানো হয়েছে: ৳500",
        message_bn="আপনার ৳500 পেআউট পাঠানো হয়েছে।",
        commit=True,
    )
    assert ds_notif_en.language == "en"
    assert ds_notif_en.title == "Payout Paid: ৳500"
