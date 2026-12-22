"""Tests for Phase 10 (Template Phase 3): Free templates, reset-defaults, demo data."""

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
    BillingCycle,
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.user import User, UserRole
from app.services import dropship_subscription_service
from app.services.storefront_section_registry import TEMPLATE_PRESETS
from tests.conftest import TEST_PASSWORD


def test_three_free_templates_are_visually_distinct_presets() -> None:
    keys = ("modern_tech", "minimal_boutique", "flash_deal")
    for k in keys:
        assert k in TEMPLATE_PRESETS
        preset = TEMPLATE_PRESETS[k]
        assert preset["style_tokens"]["primary_color"].startswith("#")
        assert len(preset["home_sections"]) >= 7

    # Distinct hero variants: split, full_bleed, slider
    hero_variants = {
        k: next(s["variant"] for s in TEMPLATE_PRESETS[k]["home_sections"] if s["type"] == "hero")
        for k in keys
    }
    assert hero_variants == {
        "modern_tech": "split",
        "minimal_boutique": "full_bleed",
        "flash_deal": "slider",
    }

    # Distinct primary colors and card/button styles
    primaries = {TEMPLATE_PRESETS[k]["style_tokens"]["primary_color"] for k in keys}
    assert len(primaries) == 3
    radii = {TEMPLATE_PRESETS[k]["style_tokens"]["radius"] for k in keys}
    assert len(radii) == 3


@pytest.mark.asyncio
async def test_reset_defaults_requires_confirm_and_demo_preview_works(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    uid = uuid.uuid4().hex[:6]
    email = f"p10-{uid}@example.com"
    slug = f"p10-shop-{uid}"

    user = User(
        email=email,
        full_name="Phase10 Partner",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_name="Phase10 Shop",
        shop_slug=slug,
        shop_phone="01700000100",
        available_balance=0,
    )
    db_session.add(profile)
    await db_session.flush()

    db_session.add(
        DropshipperStore(
            dropshipper_id=user.id,
            profile_id=profile.id,
            slug=slug,
            is_published=True,
            brand_config={"shop_name": "Phase10 Shop", "phone": "01700000100"},
        )
    )
    await db_session.commit()
    user_id = user.id

    r_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert r_login.status_code == 200
    hdr = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

    # Demo preview endpoint returns Bangla demo products & style tokens for all 3 templates
    for key in ("modern_tech", "minimal_boutique", "flash_deal"):
        r_demo = await client.get(
            f"/api/v1/dropshipper/store/builder/templates/{key}/demo",
            headers=hdr,
        )
        assert r_demo.status_code == 200
        demo = r_demo.json()
        assert demo["template_key"] == key
        assert len(demo["demo_products"]) >= 3
        assert any(p["is_verified"] for p in demo["demo_products"])

    # Reset without confirm=true fails with 422
    r_no_confirm = await client.post(
        "/api/v1/dropshipper/store/builder/reset-defaults",
        headers=hdr,
        json={"confirm": False, "template_key": "flash_deal"},
    )
    assert r_no_confirm.status_code == 422

    # Starter unlocks 1 template; flash_deal apply/reset requires Growth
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

    # Reset with confirm=true deterministically applies flash_deal preset
    r_ok = await client.post(
        "/api/v1/dropshipper/store/builder/reset-defaults",
        headers=hdr,
        json={"confirm": True, "template_key": "flash_deal"},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["template_key"] == "flash_deal"
    assert body["style_tokens"]["primary_color"] == "#dc2626"
    home = next(p for p in body["pages"] if p["page_key"] == "home")
    hero = next(s for s in home["sections"] if s["type"] == "hero")
    assert hero["variant"] == "slider"
