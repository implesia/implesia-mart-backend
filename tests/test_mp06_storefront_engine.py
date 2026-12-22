"""Tests for Phase 6 storefront section engine, versions, entitlements, backfill, and 0139."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnprocessableError
from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import (
    BillingCycle,
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.storefront_engine import StoreTemplate, StoreTemplateTier, StoreVersion
from app.models.user import User, UserRole
from app.services import dropship_subscription_service
from app.services.storefront_section_registry import (
    sanitize_rich_text_html,
    validate_link_value,
    validate_media_ref,
    validate_page_sections,
)
from scripts.backfill_storefront_versions import backfill_storefront_versions
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0139_PATH = BACKEND_ROOT / "alembic" / "versions" / "0139_storefront_section_engine.py"


def _load_0139() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0139_sf_engine", MIGRATION_0139_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _seed_partner_and_store(
    db: AsyncSession,
    *,
    is_published: bool = True,
    null_optional_configs: bool = False,
) -> tuple[User, str, DropshipperStore]:
    uid = uuid.uuid4().hex[:8]
    email = f"sf-{uid}@example.com"
    digits = "".join(str(int(c, 16) % 10) for c in uid[:8])
    user = User(
        email=email,
        full_name="Storefront Partner",
        phone=f"018{digits}",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug=f"sf-{uid}",
        shop_name=f"Gadget Zone {uid}",
        shop_phone="01711002233",
        available_balance=2000,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=f"sf-{uid}",
        is_published=is_published,
        template_id="modern_tech",
        brand_config={"shop_name": f"Gadget Zone {uid}", "phone": "01711002233"},
        hero_config={"title": "Welcome to Gadget Zone", "subtitle": "Best electronics"},
        navbar_config=None if null_optional_configs else {"show_cart": True, "links": []},
        footer_config=None if null_optional_configs else {"show_whatsapp": True},
        pages_config=None if null_optional_configs else {"about": "<p>About Gadget Zone</p>"},
    )
    db.add(store)
    await db.commit()
    return user, email, store


async def _login_partner(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_migration_0139_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "mig0139_sf.db"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id CHAR(36) PRIMARY KEY)"))
        conn.execute(
            sa.text(
                "CREATE TABLE dropshipper_stores ("
                "id CHAR(36) PRIMARY KEY, slug VARCHAR(80), template_id VARCHAR(32))"
            )
        )
        conn.execute(
            sa.text("CREATE TABLE dropshipper_plans (id CHAR(36) PRIMARY KEY, slug VARCHAR(32))")
        )

        mod = _load_0139()
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

        insp = sa.inspect(conn)
        tables = set(insp.get_table_names())
        assert {"store_templates", "store_versions", "store_pages"} <= tables
        seeded = {r[0] for r in conn.execute(sa.text("SELECT key FROM store_templates")).fetchall()}
        assert seeded == {"modern_tech", "minimal_boutique", "flash_deal"}

        store_cols = {c["name"] for c in insp.get_columns("dropshipper_stores")}
        assert {"published_version_id", "draft_version_id"} <= store_cols
        plan_cols = {c["name"] for c in insp.get_columns("dropshipper_plans")}
        assert {
            "max_custom_pages",
            "allow_multi_page_templates",
            "max_sections_per_page",
            "max_published_versions",
        } <= plan_cols

        with Operations.context(ctx):
            mod.downgrade()

        insp_after = sa.inspect(conn)
        assert "store_versions" not in insp_after.get_table_names()
        assert "store_templates" not in insp_after.get_table_names()
    engine.dispose()


def test_section_registry_sanitization_links_and_media_validation() -> None:
    dirty = (
        '<h2>Hello</h2><p onclick="alert(1)">Safe <strong>bold</strong> '
        '<a href="https://example.com" onmouseover="evil()">link</a>'
        '<a href="javascript:alert(1)">bad</a></p>'
        "<script>alert('xss')</script><iframe src='https://evil.com'></iframe>"
    )
    clean = sanitize_rich_text_html(dirty)
    assert "<script" not in clean.lower()
    assert "<iframe" not in clean.lower()
    assert "onclick" not in clean.lower()
    assert "onmouseover" not in clean.lower()
    assert "javascript:" not in clean.lower()
    assert "<h2>Hello</h2>" in clean
    assert "<strong>bold</strong>" in clean
    assert 'href="https://example.com"' in clean

    assert validate_link_value({"kind": "whatsapp", "value": "01711223344"})["kind"] == "whatsapp"
    https_link = validate_link_value({"kind": "https", "value": "https://implesiamart.com"})
    assert https_link["kind"] == "https"
    with pytest.raises(UnprocessableError):
        validate_link_value({"kind": "https", "value": "javascript:alert(1)"})

    assert validate_media_ref("/media/dropshippers/banner.jpg") == "/media/dropshippers/banner.jpg"
    with pytest.raises(UnprocessableError):
        validate_media_ref("https://evil-hotlink.example.com/img.png")

    # Disallowed PDP section on home page raises UnprocessableError
    with pytest.raises(UnprocessableError):
        validate_page_sections(
            [{"id": "buy", "type": "pdp_buy_box", "variant": "default", "enabled": True}],
            page_type="home",
            max_sections=12,
        )

    # Unknown section type raises UnprocessableError
    with pytest.raises(UnprocessableError):
        validate_page_sections(
            [{"id": "x", "type": "nonexistent_widget", "variant": "default", "enabled": True}],
            page_type="home",
            max_sections=12,
        )


@pytest.mark.anyio
async def test_builder_lifecycle_entitlements_and_public_legacy_fallback(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user, email, store = await _seed_partner_and_store(db_session, is_published=True)
    user_id = user.id
    headers = await _login_partner(client, email)

    # 1. Before any version exists, public store returns published_version=None (legacy fallback)
    pub_before = await client.get(f"/api/v1/public/stores/{store.slug}")
    assert pub_before.status_code == 200, pub_before.text
    assert pub_before.json()["published_version"] is None

    # 2. Seed a Business-tier template and confirm Starter plan sees it locked & gets 403
    db_session.add(
        StoreTemplate(
            key="mega_store",
            name_bn="মেগা স্টোর",
            name_en="Mega Store",
            tier=StoreTemplateTier.BUSINESS.value,
            is_multi_page=True,
            is_active=True,
            sort_order=10,
        )
    )
    await db_session.commit()

    tpl_res = await client.get("/api/v1/dropshipper/store/builder/templates", headers=headers)
    assert tpl_res.status_code == 200, tpl_res.text
    tpls = {t["key"]: t for t in tpl_res.json()}
    assert tpls["modern_tech"]["locked"] is False
    assert tpls["mega_store"]["locked"] is True

    lock_res = await client.post(
        "/api/v1/dropshipper/store/builder/apply-template",
        json={"template_key": "mega_store"},
        headers=headers,
    )
    assert lock_res.status_code == 403

    # 3. Get draft lazily initializes from legacy store, then save with sanitized rich text
    draft_res = await client.get("/api/v1/dropshipper/store/builder/draft", headers=headers)
    assert draft_res.status_code == 200, draft_res.text
    draft = draft_res.json()
    assert draft["status"] == "draft"
    assert any(p["page_key"] == "home" for p in draft["pages"])

    save_res = await client.put(
        "/api/v1/dropshipper/store/builder/draft",
        json={
            "note": "Initial builder edit",
            "pages": [
                {
                    "page_key": "home",
                    "page_type": "home",
                    "path": "/",
                    "title": "My Home",
                    "enabled": True,
                    "sort_order": 0,
                    "sections": [
                        {
                            "id": "hero",
                            "type": "hero",
                            "variant": "split",
                            "enabled": True,
                            "settings": {
                                "title": "Custom Hero Title",
                                "banner_image_url": "/media/dropshippers/hero.jpg",
                            },
                            "blocks": [],
                        },
                        {
                            "id": "note",
                            "type": "rich_text",
                            "variant": "default",
                            "enabled": True,
                            "settings": {
                                "title": "Info",
                                "html": "<p>Clean</p><script>bad()</script>",
                            },
                            "blocks": [],
                        },
                    ],
                }
            ],
        },
        headers=headers,
    )
    assert save_res.status_code == 200, save_res.text
    saved_sections = save_res.json()["pages"][0]["sections"]
    assert "<script" not in saved_sections[1]["settings"]["html"]

    # 4. Starter unlocks 1 template; flash_deal requires Growth. Then apply it.
    starter_flash = await client.post(
        "/api/v1/dropshipper/store/builder/apply-template",
        json={"template_key": "flash_deal"},
        headers=headers,
    )
    assert starter_flash.status_code == 403
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=user_id,
            plan_id=growth.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db_session.commit()
    apply_res = await client.post(
        "/api/v1/dropshipper/store/builder/apply-template",
        json={"template_key": "flash_deal"},
        headers=headers,
    )
    assert apply_res.status_code == 200, apply_res.text
    assert apply_res.json()["template_key"] == "flash_deal"
    home_after = next(p for p in apply_res.json()["pages"] if p["page_key"] == "home")
    hero_after = next(s for s in home_after["sections"] if s["type"] == "hero")
    assert hero_after["settings"]["title"] == "Custom Hero Title"

    # 5. Publish draft -> public store now resolves published_version
    pub_act = await client.post(
        "/api/v1/dropshipper/store/builder/publish",
        json={"note": "First live release"},
        headers=headers,
    )
    assert pub_act.status_code == 200, pub_act.text
    pub_v_id = pub_act.json()["id"]
    assert pub_act.json()["status"] == "published"

    pub_after = await client.get(f"/api/v1/public/stores/{store.slug}")
    assert pub_after.status_code == 200
    assert pub_after.json()["published_version"] is not None
    assert pub_after.json()["published_version"]["template_key"] == "flash_deal"

    # 6. List versions, restore as draft, and discard draft
    vers = await client.get("/api/v1/dropshipper/store/builder/versions", headers=headers)
    assert vers.status_code == 200
    assert len(vers.json()) >= 1

    rest = await client.post(
        f"/api/v1/dropshipper/store/builder/versions/{pub_v_id}/restore",
        headers=headers,
    )
    assert rest.status_code == 200
    assert rest.json()["status"] == "draft"

    disc = await client.delete("/api/v1/dropshipper/store/builder/draft", headers=headers)
    assert disc.status_code == 200
    assert disc.json()["discarded"] is True


@pytest.mark.anyio
async def test_idempotent_backfill_dry_run_and_apply(db_session: AsyncSession) -> None:
    _u1, _e1, pub_store = await _seed_partner_and_store(
        db_session, is_published=True, null_optional_configs=True
    )
    _u2, _e2, draft_store = await _seed_partner_and_store(
        db_session, is_published=False, null_optional_configs=True
    )

    dry = await backfill_storefront_versions(db_session, apply=False)
    assert dry["mode"] == "dry_run"
    assert dry["to_create"] == 2
    assert dry["created"] == 0
    assert dry["failed_store_ids"] == []

    applied = await backfill_storefront_versions(db_session, apply=True)
    assert applied["mode"] == "apply"
    assert applied["created"] == 2
    assert applied["failed_store_ids"] == []

    # Second run is strictly idempotent
    second = await backfill_storefront_versions(db_session, apply=True)
    assert second["created"] == 0
    assert second["skipped_existing"] >= 2

    refreshed_pub = await db_session.get(DropshipperStore, pub_store.id)
    refreshed_draft = await db_session.get(DropshipperStore, draft_store.id)
    assert refreshed_pub is not None and refreshed_pub.published_version_id is not None
    assert refreshed_draft is not None and refreshed_draft.draft_version_id is not None
    assert refreshed_draft.published_version_id is None

    v_count = len((await db_session.scalars(select(StoreVersion))).all())
    assert v_count == 2
