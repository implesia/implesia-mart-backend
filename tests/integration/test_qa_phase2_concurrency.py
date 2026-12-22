"""PostgreSQL concurrency tests for QA Phase 2 (A-04, B-13).

These tests require a real PostgreSQL database (FOR UPDATE row locks and atomic
UPDATE ... WHERE stock >= qty serialization) and run in CI with Postgres 16.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import ConflictError, PlanLimitError
from app.core.security import hash_password
from app.models.dropshipper_hybrid import DropshipperExternalProduct
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import (
    BillingCycle,
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.order import Order, OrderOrigin, OrderSource
from app.models.user import User, UserRole
from app.schemas.dropshipper_hybrid import (
    DropshipOfflineOrderCreateRequest,
    DropshipOfflineOrderItemInput,
    ExternalProductCreate,
)
from app.services import dropship_subscription_service, dropshipper_hybrid_service

pytestmark = pytest.mark.postgres


async def _seed_partner_and_store(
    pg: async_sessionmaker[AsyncSession],
    *,
    tag: str,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    async with pg() as db:
        await dropship_subscription_service.ensure_default_plans(db)
        partner = User(
            email=f"{tag}-{uuid.uuid4().hex[:8]}@example.com",
            full_name=f"Partner {tag}",
            password_hash=hash_password("partner-pass-1234"),
            role=UserRole.DROPSHIPPER,
            is_active=True,
        )
        db.add(partner)
        await db.flush()
        profile = DropshipperProfile(
            user_id=partner.id,
            shop_name=f"Shop {tag}",
            shop_slug=f"shop-{tag}-{uuid.uuid4().hex[:6]}",
            shop_phone="01700000099",
            status=DropshipperStatus.APPROVED.value,
        )
        db.add(profile)
        await db.flush()
        store = DropshipperStore(
            dropshipper_id=partner.id,
            profile_id=profile.id,
            slug=profile.shop_slug,
            is_published=True,
            template_id="modern_tech",
        )
        db.add(store)
        await db.commit()
        return partner.id, profile.id, store.id


async def _grant_growth(
    pg: async_sessionmaker[AsyncSession],
    partner_id: uuid.UUID,
) -> None:
    async with pg() as db:
        growth = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == "growth"))
        assert growth is not None
        now = datetime.now(UTC)
        db.add(
            DropshipperSubscription(
                dropshipper_id=partner_id,
                plan_id=growth.id,
                billing_cycle=BillingCycle.MONTHLY.value,
                status=SubscriptionStatus.ACTIVE.value,
                current_period_start=now - timedelta(days=1),
                current_period_end=now + timedelta(days=29),
            )
        )
        await db.commit()


async def test_a04_parallel_external_product_creates_respect_starter_cap(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    starter_id, _starter_profile_id, _starter_store_id = await _seed_partner_and_store(
        pg, tag="a04-ext-starter"
    )

    async def attempt_starter_create(idx: int) -> str:
        async with pg() as db:
            user = await db.get(User, starter_id)
            assert user is not None
            try:
                await dropshipper_hybrid_service.create_external_product(
                    db,
                    user,
                    ExternalProductCreate(
                        title=f"Starter Race Ext {idx}",
                        price=500,
                        stock=5,
                    ),
                )
                return "ok"
            except PlanLimitError as exc:
                assert exc.code == "plan_limit"
                assert exc.limit == 0
                return "plan_limit"

    starter_results = await asyncio.gather(*(attempt_starter_create(i) for i in range(4)))
    assert starter_results.count("ok") == 0
    assert starter_results.count("plan_limit") == 4

    async with pg() as db:
        starter_total = await db.scalar(
            select(func.count(DropshipperExternalProduct.id)).where(
                DropshipperExternalProduct.dropshipper_id == starter_id
            )
        )
    assert starter_total == 0

    partner_id, _profile_id, store_id = await _seed_partner_and_store(pg, tag="a04-ext")
    await _grant_growth(pg, partner_id)

    # Seed 14 existing external products (Growth cap = 15 -> exactly 1 slot left)
    async with pg() as db:
        for i in range(14):
            db.add(
                DropshipperExternalProduct(
                    dropshipper_id=partner_id,
                    store_id=store_id,
                    title=f"Existing Ext {i + 1}",
                    slug=f"existing-ext-{i + 1}",
                    price=500,
                    stock=5,
                    is_active=True,
                )
            )
        await db.commit()

    async def attempt_create(idx: int) -> str:
        async with pg() as db:
            user = await db.get(User, partner_id)
            assert user is not None
            try:
                await dropshipper_hybrid_service.create_external_product(
                    db,
                    user,
                    ExternalProductCreate(
                        title=f"Race Ext {idx}",
                        price=500,
                        stock=5,
                    ),
                )
                return "ok"
            except PlanLimitError as exc:
                assert exc.code == "plan_limit"
                assert exc.limit == 15
                return "plan_limit"

    results = await asyncio.gather(*(attempt_create(i) for i in range(6)))
    assert results.count("ok") == 1
    assert results.count("plan_limit") == 5

    async with pg() as db:
        total = await db.scalar(
            select(func.count(DropshipperExternalProduct.id)).where(
                DropshipperExternalProduct.dropshipper_id == partner_id
            )
        )
    assert total == 15


async def test_a04_parallel_offline_orders_respect_starter_monthly_cap(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    partner_id, _profile_id, store_id = await _seed_partner_and_store(pg, tag="a04-off")

    async with pg() as db:
        ext = DropshipperExternalProduct(
            dropshipper_id=partner_id,
            store_id=store_id,
            title="Offline Race Item",
            slug="offline-race-item",
            price=400,
            stock=100,
            is_active=True,
        )
        db.add(ext)
        # Seed 29 offline orders in the current month (Starter cap = 30 -> 1 slot left)
        for i in range(29):
            db.add(
                Order(
                    number=f"IM-OFFRACE-{uuid.uuid4().hex[:8].upper()}",
                    source=OrderSource.DIRECT.value,
                    origin=OrderOrigin.OFFLINE.value,
                    channel="website",
                    customer_name=f"Cust {i}",
                    phone="01700000050",
                    district="Dhaka",
                    area="Mirpur",
                    address="Road 1",
                    delivery_zone="inside",
                    subtotal=400,
                    shipping=80,
                    total=480,
                    due_amount=480,
                    dropshipper_id=partner_id,
                )
            )
        await db.commit()
        ext_id = ext.id

    async def attempt_offline(idx: int) -> str:
        async with pg() as db:
            user = await db.get(User, partner_id)
            assert user is not None
            try:
                await dropshipper_hybrid_service.create_offline_order(
                    db,
                    user,
                    DropshipOfflineOrderCreateRequest(
                        items=[
                            DropshipOfflineOrderItemInput(
                                source_type="external",
                                product_id=ext_id,
                                quantity=1,
                                selling_price=400,
                            )
                        ],
                        customer_name=f"Race Buyer {idx}",
                        phone="01700000051",
                        district="Dhaka",
                        area="Uttara",
                        address="Sector 7",
                    ),
                    idempotency_key=f"off-race-{idx}-{uuid.uuid4().hex[:8]}",
                )
                return "ok"
            except PlanLimitError as exc:
                assert exc.code == "plan_limit"
                return "plan_limit"

    results = await asyncio.gather(*(attempt_offline(i) for i in range(4)))
    assert results.count("ok") == 1
    assert results.count("plan_limit") == 3

    async with pg() as db:
        total = await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id == partner_id,
                Order.origin == OrderOrigin.OFFLINE.value,
            )
        )
    assert total == 30


async def test_b13_parallel_external_orders_prevent_stock_oversell(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    partner_id, profile_id, store_id = await _seed_partner_and_store(pg, tag="b13-stock")

    async with pg() as db:
        ext = DropshipperExternalProduct(
            dropshipper_id=partner_id,
            store_id=store_id,
            title="Last Unit Item",
            slug="last-unit-item",
            price=950,
            stock=1,
            is_active=True,
        )
        db.add(ext)
        await db.commit()
        ext_id = ext.id

    async def attempt_order(idx: int) -> str:
        async with pg() as db:
            owner = await db.get(User, partner_id)
            profile = await db.get(DropshipperProfile, profile_id)
            ext_row = await db.get(DropshipperExternalProduct, ext_id)
            assert owner is not None and profile is not None and ext_row is not None
            try:
                await dropshipper_hybrid_service.create_partner_external_order(
                    db,
                    owner=owner,
                    profile=profile,
                    items=[(ext_row, 1, None)],
                    customer_name=f"Stock Buyer {idx}",
                    phone="01700000060",
                    district="Dhaka",
                    area="Banani",
                    address="Road 11",
                )
                return "ok"
            except ConflictError as exc:
                assert exc.code == "out_of_stock"
                await db.rollback()
                return "out_of_stock"

    results = await asyncio.gather(attempt_order(1), attempt_order(2))
    assert results.count("ok") == 1
    assert results.count("out_of_stock") == 1

    async with pg() as db:
        remaining = await db.scalar(
            select(DropshipperExternalProduct.stock).where(DropshipperExternalProduct.id == ext_id)
        )
    assert remaining == 0
