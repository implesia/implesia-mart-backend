"""Phase 16: Final Ready-for-Marketing QA checkpoint tests (feeds, sitemap, retail & load smoke)."""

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
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.product import Product
from app.models.user import User, UserRole


@pytest.mark.asyncio
async def test_phase16_sitemap_slugs_and_product_feed_xml(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    slug = f"p16-pub-{uuid.uuid4().hex[:6]}"
    plan = await db_session.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == "starter"))
    if plan is None:
        plan = DropshipperPlan(
            slug="starter",
            name="Starter",
            name_bn="স্টার্টার",
            monthly_price=0,
            yearly_price=0,
            is_active=True,
        )
        db_session.add(plan)
        await db_session.flush()

    user = User(
        email=f"p16-{slug}@example.com",
        password_hash=hash_password("StrongPass123!"),
        full_name="Marketing QA Partner",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED,
        shop_name="QA Gadget Store",
        shop_slug=slug,
        shop_phone="01719000111",
        available_balance=0,
    )
    db_session.add(profile)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
    )
    db_session.add(store)

    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=user.id,
            plan_id=plan.id,
            status=SubscriptionStatus.ACTIVE,
            billing_cycle=BillingCycle.MONTHLY,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )

    prod_slug = f"p16-earbuds-{uuid.uuid4().hex[:6]}"
    db_session.add(
        Product(
            slug=prod_slug,
            title="QA Wireless Earbuds",
            price=1490,
            status="available",
            image_src="/media/products/qa-earbuds.webp",
            content={},
        )
    )
    await db_session.commit()

    # 1. Sitemap slugs endpoint lists the published partner store
    smap = await client.get("/api/v1/public/stores/sitemap-slugs")
    assert smap.status_code == 200
    assert "max-age=300" in smap.headers.get("cache-control", "")
    slugs = [item["slug"] for item in smap.json()["items"]]
    assert slug in slugs

    # 2. Google Merchant Center / Meta Catalog XML feed is valid RSS
    feed = await client.get("/api/v1/feeds/products.xml")
    assert feed.status_code == 200
    assert "application/xml" in feed.headers.get("content-type", "")
    assert "<rss" in feed.text
    assert "<channel>" in feed.text

    # 3. Rapid repeated load smoke test (10 public storefront GETs)
    for _ in range(10):
        resp = await client.get(f"/api/v1/public/stores/{slug}")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "private, no-store"
        assert "s-maxage" not in (resp.headers.get("cache-control") or "")
