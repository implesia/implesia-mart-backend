"""QA Fix Phase 7 tests: store default_language, migration 0152, and bilingual API errors."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.user import User, UserRole
from app.schemas.dropshipper_store import DropshipperStoreUpdate
from app.services import dropshipper_store_service

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _load_0152():
    path = BACKEND_ROOT / "alembic" / "versions" / "0152_store_default_language.py"
    spec = importlib.util.spec_from_file_location("mig_0152", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_0152_migration_single_head_and_upgrade_downgrade(tmp_path: Path) -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected a single Alembic head, got {heads}"
    ancestors = {r.revision for r in script.walk_revisions(base="base", head=heads[0])}
    assert "0152" in ancestors

    mig = _load_0152()
    db_file = tmp_path / "mig_0152.db"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_stores ("
                "id VARCHAR(36) PRIMARY KEY, "
                "slug VARCHAR(80) NOT NULL"
                ")"
            )
        )
        conn.execute(
            sa.text("INSERT INTO dropshipper_stores (id, slug) VALUES ('s1', 'existing-shop')")
        )

        # upgrade -> existing row gets server default 'bn'
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        cols = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_stores")}
        assert "default_language" in cols
        val = conn.execute(
            sa.text("SELECT default_language FROM dropshipper_stores WHERE id = 's1'")
        ).scalar_one()
        assert val == "bn"

        # downgrade -> column removed, row preserved
        with Operations.context(MigrationContext.configure(conn)):
            mig.downgrade()
        cols_after_down = {c["name"] for c in sa.inspect(conn).get_columns("dropshipper_stores")}
        assert "default_language" not in cols_after_down
        slug = conn.execute(
            sa.text("SELECT slug FROM dropshipper_stores WHERE id = 's1'")
        ).scalar_one()
        assert slug == "existing-shop"

        # upgrade again -> idempotent and default 'bn' restored
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        val_again = conn.execute(
            sa.text("SELECT default_language FROM dropshipper_stores WHERE id = 's1'")
        ).scalar_one()
        assert val_again == "bn"
    engine.dispose()


async def test_b10_store_default_language_round_trip(db_session: AsyncSession) -> None:
    user = User(
        email="b10-lang-partner@example.com",
        full_name="B10 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="B10 Language Shop",
        shop_slug="b10-lang-shop",
        shop_phone="01700000077",
        status=DropshipperStatus.APPROVED.value,
        nid_number="1234567890",
    )
    db_session.add(profile)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug="b10-lang-shop",
        is_published=True,
        brand_config={"shop_name": "B10 Language Shop", "phone": "01700000077"},
    )
    db_session.add(store)
    await db_session.commit()

    # Default is 'bn'
    mine_default = await dropshipper_store_service.get_my_store(db_session, user)
    assert mine_default.default_language == "bn"
    pub_default = await dropshipper_store_service.public_get_store(db_session, "b10-lang-shop")
    assert pub_default.default_language == "bn"

    # Update to 'en'
    updated = await dropshipper_store_service.update_my_store(
        db_session, user, DropshipperStoreUpdate(default_language="en")
    )
    assert updated.default_language == "en"
    pub_en = await dropshipper_store_service.public_get_store(db_session, "b10-lang-shop")
    assert pub_en.default_language == "en"

    # Switch back to 'bn'
    reverted = await dropshipper_store_service.update_my_store(
        db_session, user, DropshipperStoreUpdate(default_language="bn")
    )
    assert reverted.default_language == "bn"


async def test_b10_bilingual_errors_across_services(db_session: AsyncSession) -> None:
    import pytest
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.core.exceptions import (
        NotFoundError,
        UnprocessableError,
        register_exception_handlers,
    )
    from app.services import storefront_domain_service, storefront_pages_service, turnstile

    # 1) Domain validation error carries EN message, BN message_bn, and code
    with pytest.raises(UnprocessableError) as dom_exc:
        storefront_domain_service.normalize_and_validate_hostname("https://bad/domain")
    assert dom_exc.value.code == "invalid_hostname"
    assert dom_exc.value.message.startswith("Enter only")
    assert dom_exc.value.message_bn and "ডোমেইন" in dom_exc.value.message_bn

    # 2) Storefront contact inquiry on missing store carries EN + BN + code
    with pytest.raises(NotFoundError) as page_exc:
        await storefront_pages_service.submit_public_contact_inquiry(
            db_session,
            "nonexistent-store-xyz",
            storefront_pages_service.StorefrontContactCreateRequest(
                sender_name="Test Buyer",
                sender_phone="01700000000",
                sender_email="buyer@example.com",
                message="Hello from test",
            ),
        )
    assert page_exc.value.code == "store_not_found"
    assert "unavailable" in page_exc.value.message.lower()
    assert page_exc.value.message_bn and "স্টোর" in page_exc.value.message_bn

    # 3) TurnstileFailed carries EN + BN + code
    ts_err = turnstile.TurnstileFailed()
    assert ts_err.code == "turnstile_failed"
    assert "Security check failed" in ts_err.message
    assert ts_err.message_bn == turnstile.FAILED_MESSAGE_BN

    # 4) HTTP exception handler serializes code, message, and message_bn on any AppError
    mini = FastAPI()
    register_exception_handlers(mini)

    @mini.get("/boom-domain")
    async def _boom() -> None:
        storefront_domain_service.normalize_and_validate_hostname("192.168.1.1")

    async with AsyncClient(transport=ASGITransport(app=mini), base_url="http://test") as client:
        resp = await client.get("/boom-domain")
    assert resp.status_code == 422
    err = resp.json()["error"]
    assert err["code"] == "invalid_hostname"
    assert "IP addresses" in err["message"]
    assert "IP অ্যাড্রেস" in err["message_bn"]
