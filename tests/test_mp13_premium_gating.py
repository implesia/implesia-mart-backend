"""Tests for Phase 13 (Template Phase 6): Plan gating matrix, 2 premium templates, 7-day grace."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.user import User, UserRole
from app.services import storefront_grace_service as grace_svc
from tests.conftest import TEST_PASSWORD


async def _seed_partner_with_plan(
    db: AsyncSession,
    *,
    plan_slug: str,
    allow_multi_page: bool,
    max_custom_pages: int,
) -> dict[str, str]:
    uid = uuid.uuid4().hex[:6]
    email = f"p13-{plan_slug}-{uid}@example.com"
    slug = f"p13-{plan_slug}-{uid}"

    plan = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == plan_slug))
    if plan is None:
        plan = DropshipperPlan(
            slug=plan_slug,
            name=plan_slug.title(),
            monthly_price=999 if allow_multi_page else 0,
            max_custom_pages=max_custom_pages,
            allow_multi_page_templates=allow_multi_page,
            max_sections_per_page=16 if allow_multi_page else 12,
            max_published_versions=10,
            is_active=True,
        )
        db.add(plan)
        await db.flush()
    else:
        plan.allow_multi_page_templates = allow_multi_page
        plan.max_custom_pages = max_custom_pages

    user = User(
        email=email,
        full_name=f"Partner {plan_slug}",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_name=f"Shop {plan_slug}",
        shop_slug=slug,
        shop_phone="01700000133",
        available_balance=0,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        brand_config={"shop_name": f"Shop {plan_slug}", "phone": "01700000133"},
    )
    db.add(store)

    now = datetime.now(UTC)
    sub = DropshipperSubscription(
        dropshipper_id=user.id,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE.value,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=30),
    )
    db.add(sub)
    await db.commit()

    return {
        "email": email,
        "slug": slug,
        "user_id": str(user.id),
        "store_id": str(store.id),
        "sub_id": str(sub.id),
    }


@pytest.mark.asyncio
async def test_phase13_plan_gating_matrix_and_seven_day_grace_lifecycle(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # 1. Starter partner sees all 5 templates, 2 business templates locked, API bypass blocked
    starter = await _seed_partner_with_plan(
        db_session,
        plan_slug="starter",
        allow_multi_page=False,
        max_custom_pages=0,
    )
    r_st_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": starter["email"], "password": TEST_PASSWORD},
    )
    assert r_st_login.status_code == 200
    st_hdr = {"Authorization": f"Bearer {r_st_login.json()['access_token']}"}

    r_tpls = await client.get("/api/v1/dropshipper/store/builder/templates", headers=st_hdr)
    assert r_tpls.status_code == 200
    tpl_map = {t["key"]: t for t in r_tpls.json()}
    assert len(tpl_map) == 5
    assert tpl_map["modern_tech"]["locked"] is False
    assert tpl_map["mega_store"]["locked"] is True
    assert tpl_map["brand_showcase"]["locked"] is True

    # Locked template demo preview still works (never applies or publishes)
    r_demo = await client.get(
        "/api/v1/dropshipper/store/builder/templates/mega_store/demo", headers=st_hdr
    )
    assert r_demo.status_code == 200

    # UI-bypass attempts on Starter must fail with 403
    r_apply_blocked = await client.post(
        "/api/v1/dropshipper/store/builder/apply-template",
        headers=st_hdr,
        json={"template_key": "mega_store"},
    )
    assert r_apply_blocked.status_code == 403

    r_reset_blocked = await client.post(
        "/api/v1/dropshipper/store/builder/reset-defaults",
        headers=st_hdr,
        json={"confirm": True, "template_key": "brand_showcase"},
    )
    assert r_reset_blocked.status_code == 403

    # 2. Business partner unlocks all 5 templates, applies + publishes mega_store + custom page
    biz = await _seed_partner_with_plan(
        db_session,
        plan_slug="business",
        allow_multi_page=True,
        max_custom_pages=20,
    )
    r_biz_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": biz["email"], "password": TEST_PASSWORD},
    )
    assert r_biz_login.status_code == 200
    biz_hdr = {"Authorization": f"Bearer {r_biz_login.json()['access_token']}"}

    r_biz_apply = await client.post(
        "/api/v1/dropshipper/store/builder/apply-template",
        headers=biz_hdr,
        json={"template_key": "mega_store"},
    )
    assert r_biz_apply.status_code == 200
    assert r_biz_apply.json()["template_key"] == "mega_store"

    r_custom = await client.post(
        "/api/v1/dropshipper/store/builder/pages",
        headers=biz_hdr,
        json={"slug": "vip-sale", "title": "VIP Sale"},
    )
    assert r_custom.status_code == 200

    r_pub = await client.post(
        "/api/v1/dropshipper/store/builder/publish",
        headers=biz_hdr,
        json={"note": "Go live with mega_store"},
    )
    assert r_pub.status_code == 200

    # 3. Downgrade Business -> Starter: verify 7-day grace timeline with frozen timestamps
    starter_plan = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "starter")
    )
    biz_plan = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "business")
    )
    assert starter_plan is not None and biz_plan is not None
    sub = await db_session.get(DropshipperSubscription, uuid.UUID(biz["sub_id"]))
    store = await db_session.get(DropshipperStore, uuid.UUID(biz["store_id"]))
    assert sub is not None and store is not None

    sub.plan_id = starter_plan.id
    await db_session.commit()

    day0 = datetime.now(UTC)
    res_d0 = await grace_svc.evaluate_store_premium_grace(db_session, store, now=day0)
    await db_session.commit()
    assert res_d0["action"] == "grace_started"
    assert store.premium_grace_reminded_day == 7

    # During grace (day 4): custom page STILL visible & reminder advances to day 3
    res_d4 = await grace_svc.evaluate_store_premium_grace(
        db_session, store, now=day0 + timedelta(days=4)
    )
    await db_session.commit()
    assert res_d4["action"] == "in_grace"
    assert store.premium_grace_reminded_day == 3

    r_pub_grace = await client.get(f"/api/v1/public/stores/{biz['slug']}")
    assert r_pub_grace.status_code == 200
    grace_paths = {p["path"] for p in r_pub_grace.json()["published_version"]["pages"]}
    assert "/p/vip-sale" in grace_paths

    # After grace expires (day 8): auto-switches to free template, hides custom page without delete
    res_d8 = await grace_svc.evaluate_store_premium_grace(
        db_session, store, now=day0 + timedelta(days=8)
    )
    await db_session.commit()
    assert res_d8["action"] == "downgraded_to_free"
    assert res_d8["to_template"] == "modern_tech"
    assert store.downgraded_from_template_key == "mega_store"

    r_pub_after = await client.get(f"/api/v1/public/stores/{biz['slug']}")
    assert r_pub_after.status_code == 200
    after_ver = r_pub_after.json()["published_version"]
    assert after_ver["template_key"] == "modern_tech"
    assert "/p/vip-sale" not in {p["path"] for p in after_ver["pages"]}

    # 4. Re-upgrade to Business restores mega_store & custom page without data loss
    sub.plan_id = biz_plan.id
    await db_session.commit()
    db_session.expire_all()
    store_reloaded = await db_session.get(DropshipperStore, uuid.UUID(biz["store_id"]))
    assert store_reloaded is not None
    res_up = await grace_svc.evaluate_store_premium_grace(
        db_session, store_reloaded, now=day0 + timedelta(days=9)
    )
    await db_session.commit()
    assert res_up["action"] == "restored"

    r_pub_restored = await client.get(f"/api/v1/public/stores/{biz['slug']}")
    assert r_pub_restored.status_code == 200
    restored_ver = r_pub_restored.json()["published_version"]
    assert restored_ver["template_key"] == "mega_store"
    assert "/p/vip-sale" in {p["path"] for p in restored_ver["pages"]}
