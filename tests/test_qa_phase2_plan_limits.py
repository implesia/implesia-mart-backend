"""Phase 2 QA tests: plan limits, scheduler, entitlements, stock atomicity, plan_limit 403."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.order import Order, OrderOrigin
from app.models.user import User, UserRole
from app.services import dropship_subscription_service


async def test_a20_offline_monthly_quota_uses_asia_dhaka_boundary(
    db_session: AsyncSession,
) -> None:
    partner = User(
        email="dhaka-quota@example.com",
        full_name="Dhaka Quota Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()

    dhaka = ZoneInfo("Asia/Dhaka")
    # 2026-04-30 23:30 Asia/Dhaka == 2026-04-30 17:30 UTC (still April in Dhaka)
    april_order_time = datetime(2026, 4, 30, 23, 30, tzinfo=dhaka).astimezone(UTC)
    # 2026-05-01 00:30 Asia/Dhaka == 2026-04-30 18:30 UTC (already May in Dhaka, April in UTC!)
    may_order_time = datetime(2026, 5, 1, 0, 30, tzinfo=dhaka).astimezone(UTC)

    for num, created_at in (
        ("IM-DHAKA-APR", april_order_time),
        ("IM-DHAKA-MAY", may_order_time),
    ):
        db_session.add(
            Order(
                number=num,
                source="direct",
                origin=OrderOrigin.OFFLINE.value,
                status="new",
                customer_name="Test Buyer",
                phone="01700000001",
                district="Dhaka",
                area="Mirpur",
                address="House 1",
                delivery_zone="inside",
                payment_method="cod",
                subtotal=500,
                shipping=70,
                total=570,
                dropshipper_id=partner.id,
                created_at=created_at,
            )
        )
    await db_session.commit()

    # Check at 2026-05-01 01:00 Asia/Dhaka (2026-04-30 19:00 UTC)
    check_now = datetime(2026, 5, 1, 1, 0, tzinfo=dhaka).astimezone(UTC)
    usage = await dropship_subscription_service._usage_counts(db_session, partner.id, now=check_now)
    assert usage.monthly_offline_orders_count == 1


async def test_a03_scheduler_registers_grace_sweep_and_domain_sync(
    db_session: AsyncSession,
) -> None:
    from datetime import timedelta

    from app.models.dropshipper_store import DropshipperStore
    from app.models.storefront_domain import CustomDomainStatus, StorefrontCustomDomain
    from app.services import scheduler_service

    assert "premium_grace_sweep" in scheduler_service.JOB_REGISTRY
    assert "custom_domain_sync" in scheduler_service.JOB_REGISTRY

    configs = await scheduler_service.ensure_default_job_configs(db_session)
    by_name = {c.job_name: c for c in configs}
    assert by_name["premium_grace_sweep"].interval_minutes == 60
    assert by_name["custom_domain_sync"].interval_minutes == 15

    # Expired Business partner past grace with premium template + active custom domain
    partner = User(
        email="grace-sweep@example.com",
        full_name="Grace Sweep Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()

    from app.models.dropshipping import DropshipperProfile, DropshipperStatus

    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="Grace Sweep Shop",
        shop_slug="grace-sweep-shop",
        shop_phone="01700000002",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()

    from app.models.storefront_engine import StoreVersion

    now = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="grace-sweep-shop",
        template_id="modern_tech",
        last_free_template_key="modern_tech",
        premium_grace_ends_at=now - timedelta(hours=2),
    )
    db_session.add(store)
    await db_session.flush()

    pub_ver = StoreVersion(
        store_id=store.id,
        version_number=1,
        status="published",
        template_key="mega_store",
    )
    db_session.add(pub_ver)
    await db_session.flush()
    store.published_version_id = pub_ver.id

    domain = StorefrontCustomDomain(
        store_id=store.id,
        hostname="shop.gracesweep.example.com",
        status=CustomDomainStatus.ACTIVE.value,
        is_primary=True,
    )
    db_session.add(domain)
    await db_session.commit()

    # First run downgrades template & suspends domain (keeps record)
    counts1 = await scheduler_service.JOB_REGISTRY["premium_grace_sweep"](db_session, now)
    assert counts1["scanned"] >= 1
    assert counts1["downgraded_to_free"] == 1
    await db_session.refresh(store)
    await db_session.refresh(pub_ver)
    await db_session.refresh(domain)
    assert pub_ver.template_key == "modern_tech"
    assert store.downgraded_from_template_key == "mega_store"
    assert domain.status == CustomDomainStatus.SUSPENDED.value

    # Second run is idempotent (no further downgrade)
    counts2 = await scheduler_service.JOB_REGISTRY["premium_grace_sweep"](db_session, now)
    assert counts2["downgraded_to_free"] == 0

    # custom_domain_sync handler is callable and idempotent
    sync_counts = await scheduler_service.JOB_REGISTRY["custom_domain_sync"](db_session, now)
    assert sync_counts["scanned"] == 0


async def test_a04_a22_profile_lock_and_external_product_cap(
    db_session: AsyncSession,
    monkeypatch,
) -> None:
    import pytest

    from app.core.exceptions import AppError
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus
    from app.schemas.dropshipper_hybrid import ExternalProductCreate
    from app.services import dropshipper_hybrid_service

    partner = User(
        email="limit-lock@example.com",
        full_name="Limit Lock Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="Limit Lock Shop",
        shop_slug="limit-lock-shop",
        shop_phone="01700000003",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.commit()

    # Growth allows up to 15 own external products; Starter is covered separately.
    from datetime import timedelta

    from sqlalchemy import select

    from app.models.dropshipper_subscription import (
        BillingCycle,
        DropshipperPlan,
        DropshipperSubscription,
        SubscriptionStatus,
    )

    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=growth.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db_session.commit()

    lock_calls: list[object] = []
    orig_lock = dropship_subscription_service._lock_profile

    async def spy_lock(db, dropshipper_id):
        lock_calls.append(dropshipper_id)
        return await orig_lock(db, dropshipper_id)

    monkeypatch.setattr(dropship_subscription_service, "_lock_profile", spy_lock)

    for idx in range(15):
        await dropshipper_hybrid_service.create_external_product(
            db_session,
            partner,
            ExternalProductCreate(title=f"Ext Item {idx + 1}", price=500, stock=5),
        )

    assert len(lock_calls) == 15

    # 16th external product on Growth must fail
    with pytest.raises(AppError) as exc_info:
        await dropshipper_hybrid_service.create_external_product(
            db_session,
            partner,
            ExternalProductCreate(title="Ext Item 16", price=500, stock=5),
        )
    assert exc_info.value.status_code == 403
    assert exc_info.value.limit == 15
    assert len(lock_calls) == 16


async def test_b13_atomic_external_product_stock_decrement_prevents_oversell(
    db_session: AsyncSession,
) -> None:
    import pytest

    from app.core.exceptions import ConflictError
    from app.models.dropshipper_hybrid import DropshipperExternalProduct
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus
    from app.schemas.dropshipper_hybrid import ExternalProductCreate
    from app.services import dropshipper_hybrid_service

    partner = User(
        email="stock-race@example.com",
        full_name="Stock Race Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="Stock Race Shop",
        shop_slug="stock-race-shop",
        shop_phone="01700000004",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.commit()

    from datetime import timedelta

    from sqlalchemy import select

    from app.models.dropshipper_subscription import (
        BillingCycle,
        DropshipperPlan,
        DropshipperSubscription,
        SubscriptionStatus,
    )

    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=growth.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db_session.commit()

    created = await dropshipper_hybrid_service.create_external_product(
        db_session,
        partner,
        ExternalProductCreate(title="Limited Stock Watch", price=1200, stock=1),
    )
    ext_row = await db_session.get(DropshipperExternalProduct, created.id)
    assert ext_row is not None

    # First order takes the last unit
    await dropshipper_hybrid_service.create_partner_external_order(
        db_session,
        owner=partner,
        profile=profile,
        items=[(ext_row, 1, None)],
        customer_name="Buyer One",
        phone="01700000011",
        district="Dhaka",
        area="Mirpur",
        address="House 1",
    )
    await db_session.commit()
    await db_session.refresh(ext_row)
    assert ext_row.stock == 0

    # Second order must fail with 409 out_of_stock and never make stock negative
    with pytest.raises(ConflictError) as exc_info:
        await dropshipper_hybrid_service.create_partner_external_order(
            db_session,
            owner=partner,
            profile=profile,
            items=[(ext_row, 1, None)],
            customer_name="Buyer Two",
            phone="01700000012",
            district="Dhaka",
            area="Mirpur",
            address="House 2",
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "out_of_stock"
    await db_session.refresh(ext_row)
    assert ext_row.stock == 0


async def test_b05_admin_free_plan_grant_caps_and_audit(
    db_session: AsyncSession,
) -> None:
    import pytest
    from sqlalchemy import select

    from app.core.exceptions import UnprocessableError
    from app.models.audit_event import AuditAction, AuditEvent
    from app.models.dropshipper_subscription import DropshipperPlan
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus
    from app.schemas.dropshipper_subscription import AdminGrantSubscriptionRequest

    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None

    editor = User(
        email="grant-editor@example.com",
        full_name="Editor Admin",
        password_hash=hash_password("editor-pass-1234"),
        role=UserRole.EDITOR,
        is_active=True,
    )
    superadmin = User(
        email="grant-super@example.com",
        full_name="Super Admin",
        password_hash=hash_password("super-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    partner = User(
        email="grant-partner@example.com",
        full_name="Grant Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add_all([editor, superadmin, partner])
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="Grant Shop",
        shop_slug="grant-shop",
        shop_phone="01700000005",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.commit()

    # Editor granting 3650 days -> 422
    with pytest.raises(UnprocessableError) as exc_ed:
        await dropship_subscription_service.admin_grant_subscription(
            db_session,
            profile_id=profile.id,
            payload=AdminGrantSubscriptionRequest(
                plan_id=growth.id, duration_days=3650, reason="Promo grant"
            ),
            actor=editor,
        )
    assert exc_ed.value.status_code == 422
    assert "90" in exc_ed.value.message

    # Superadmin granting 365 days -> OK + audit row recorded
    res = await dropship_subscription_service.admin_grant_subscription(
        db_session,
        profile_id=profile.id,
        payload=AdminGrantSubscriptionRequest(
            plan_id=growth.id, duration_days=365, reason="Annual partner agreement"
        ),
        actor=superadmin,
    )
    assert res.plan.slug == "growth"

    audit_row = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.actor_user_id == superadmin.id,
            AuditEvent.action == AuditAction.DROPSHIPPER_PLAN_GRANTED.value,
        )
    )
    assert audit_row is not None

    # Superadmin granting 366 days -> 422
    with pytest.raises(UnprocessableError) as exc_sup:
        await dropship_subscription_service.admin_grant_subscription(
            db_session,
            profile_id=profile.id,
            payload=AdminGrantSubscriptionRequest(
                plan_id=growth.id, duration_days=366, reason="Too long"
            ),
            actor=superadmin,
        )
    assert exc_sup.value.status_code == 422
    assert "365" in exc_sup.value.message


async def test_a05_read_time_gating_gtm_and_over_limit_external_products(
    db_session: AsyncSession,
) -> None:
    from datetime import timedelta

    from sqlalchemy import select

    from app.models.dropshipper_hybrid import DropshipperExternalProduct
    from app.models.dropshipper_store import DropshipperStore
    from app.models.dropshipper_subscription import DropshipperPlan
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus
    from app.schemas.dropshipper_subscription import AdminGrantSubscriptionRequest
    from app.services import dropshipper_hybrid_service, dropshipper_store_service

    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None

    superadmin = User(
        email="a05-super@example.com",
        full_name="A05 Super",
        password_hash=hash_password("super-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    partner = User(
        email="a05-partner@example.com",
        full_name="A05 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add_all([superadmin, partner])
    await db_session.flush()

    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="A05 Shop",
        shop_slug="a05-shop",
        shop_phone="01700000006",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="a05-shop",
        is_published=True,
        template_id="modern_tech",
        gtm_id="GTM-TEST1234",
    )
    db_session.add(store)
    await db_session.flush()

    base_time = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    for i in range(7):
        db_session.add(
            DropshipperExternalProduct(
                dropshipper_id=partner.id,
                store_id=store.id,
                title=f"A05 Product {i + 1}",
                slug=f"a05-product-{i + 1}",
                price=600,
                stock=5,
                is_active=True,
                created_at=base_time + timedelta(minutes=i),
            )
        )
    await db_session.commit()

    # On Starter (effective plan), GTM is suppressed and no external products are public
    pub_starter = await dropshipper_store_service.public_get_store(db_session, "a05-shop")
    assert pub_starter.gtm_id is None
    pub_products = await dropshipper_store_service.public_list_products(db_session, "a05-shop")
    ext_public = [p for p in pub_products.items if p.source_type == "external"]
    assert len(ext_public) == 0

    # Dashboard still shows all 7 with every row flagged hidden_over_plan_limit=True
    dash = await dropshipper_hybrid_service.list_external_products(db_session, partner)
    assert dash.total == 7
    assert sum(1 for item in dash.items if item.hidden_over_plan_limit) == 7

    # Re-grant Growth -> stored GTM and all 7 products become visible again without data loss
    await dropship_subscription_service.admin_grant_subscription(
        db_session,
        profile_id=profile.id,
        payload=AdminGrantSubscriptionRequest(
            plan_id=growth.id, duration_days=30, reason="Re-upgrade test"
        ),
        actor=superadmin,
    )
    pub_growth = await dropshipper_store_service.public_get_store(db_session, "a05-shop")
    assert pub_growth.gtm_id == "GTM-TEST1234"
    pub_products_growth = await dropshipper_store_service.public_list_products(
        db_session, "a05-shop"
    )
    assert len([p for p in pub_products_growth.items if p.source_type == "external"]) == 7
    dash_growth = await dropshipper_hybrid_service.list_external_products(db_session, partner)
    assert sum(1 for item in dash_growth.items if item.hidden_over_plan_limit) == 0


async def test_a17_public_landing_funnel_endpoint_gated_on_server(
    client,
    db_session: AsyncSession,
) -> None:
    from sqlalchemy import select

    from app.models.dropshipper_hybrid import DropshipperExternalProduct
    from app.models.dropshipper_store import DropshipperStore
    from app.models.dropshipper_subscription import DropshipperPlan
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus
    from app.schemas.dropshipper_subscription import AdminGrantSubscriptionRequest

    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None

    superadmin = User(
        email="a17-super@example.com",
        full_name="A17 Super",
        password_hash=hash_password("super-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    partner = User(
        email="a17-partner@example.com",
        full_name="A17 Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add_all([superadmin, partner])
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="A17 Shop",
        shop_slug="a17-shop",
        shop_phone="01700000007",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()
    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="a17-shop",
        is_published=True,
        template_id="modern_tech",
    )
    db_session.add(store)
    await db_session.flush()
    db_session.add(
        DropshipperExternalProduct(
            dropshipper_id=partner.id,
            store_id=store.id,
            title="Funnel Item",
            slug="funnel-item",
            price=890,
            stock=10,
            is_active=True,
        )
    )
    growth_id = growth.id
    profile_id = profile.id
    await db_session.commit()

    # Starter -> 404 on server
    res_starter = await client.get("/api/v1/public/stores/a17-shop/lp/funnel-item")
    assert res_starter.status_code == 404

    # Growth -> 200
    await db_session.refresh(superadmin)
    await dropship_subscription_service.admin_grant_subscription(
        db_session,
        profile_id=profile_id,
        payload=AdminGrantSubscriptionRequest(
            plan_id=growth_id, duration_days=30, reason="Enable funnel"
        ),
        actor=superadmin,
    )
    res_growth = await client.get("/api/v1/public/stores/a17-shop/lp/funnel-item")
    assert res_growth.status_code == 200
    assert res_growth.json()["slug"] == "funnel-item"


async def test_plan_limit_403_shape_across_gated_endpoints(
    client,
    db_session: AsyncSession,
) -> None:
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus

    password = "partner-pass-1234"
    partner = User(
        email="planlimit@example.com",
        full_name="Plan Limit Partner",
        password_hash=hash_password(password),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    db_session.add(
        DropshipperProfile(
            user_id=partner.id,
            shop_name="Plan Limit Shop",
            shop_slug="plan-limit-shop",
            shop_phone="01700000008",
            status=DropshipperStatus.APPROVED.value,
        )
    )
    await db_session.commit()

    login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": "planlimit@example.com", "password": password},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # 1. Incomplete orders on Starter -> 403 plan_limit
    inc = await client.get("/api/v1/dropshipper/incomplete-orders", headers=headers)
    assert inc.status_code == 403
    inc_err = inc.json()["error"]
    assert inc_err["code"] == "plan_limit"
    assert inc_err["required_plan"] == "growth"
    assert inc_err["current_plan"] == "starter"
    assert inc_err["message_bn"]

    # 2. Starter max_external_products = 0 -> first create returns 403 plan_limit
    first = await client.post(
        "/api/v1/dropshipper/external-products",
        headers=headers,
        json={"title": "Limit Item 1", "price": 450, "stock": 3},
    )
    assert first.status_code == 403
    first_err = first.json()["error"]
    assert first_err["code"] == "plan_limit"
    assert first_err["required_plan"] == "growth"
    assert first_err["current_plan"] == "starter"
    assert first_err["limit"] == 0
    assert first_err["message_bn"]


async def test_a05_hidden_external_product_rejected_in_public_quote_and_order_then_restored(
    db_session: AsyncSession,
) -> None:
    from sqlalchemy import select

    from app.core.exceptions import UnprocessableError
    from app.models.dropshipper_hybrid import DropshipperExternalProduct
    from app.models.dropshipper_store import DropshipperStore
    from app.models.dropshipper_subscription import DropshipperPlan
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus
    from app.schemas.dropshipper_store import (
        PublicStoreOrderCreateRequest,
        PublicStoreOrderItemInput,
        PublicStoreOrderQuoteRequest,
    )
    from app.schemas.dropshipper_subscription import AdminGrantSubscriptionRequest
    from app.services import dropshipper_store_service

    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None

    superadmin = User(
        email="a05-ord-super@example.com",
        full_name="A05 Order Super",
        password_hash=hash_password("super-pass-1234"),
        role=UserRole.SUPERADMIN,
        is_active=True,
    )
    partner = User(
        email="a05-ord-partner@example.com",
        full_name="A05 Order Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add_all([superadmin, partner])
    await db_session.flush()

    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="A05 Order Shop",
        shop_slug="a05-order-shop",
        shop_phone="01700000009",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="a05-order-shop",
        is_published=True,
        template_id="modern_tech",
    )
    db_session.add(store)
    await db_session.flush()

    base_ts = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    created_products: list[DropshipperExternalProduct] = []
    for i in range(7):
        ep = DropshipperExternalProduct(
            dropshipper_id=partner.id,
            store_id=store.id,
            title=f"A05 Order Ext {i + 1}",
            slug=f"a05-order-ext-{i + 1}",
            price=600,
            stock=5,
            is_active=True,
            created_at=base_ts + timedelta(minutes=i),
        )
        db_session.add(ep)
        created_products.append(ep)
    await db_session.flush()
    # Starter max_external_products = 0, so every seeded external product is hidden.
    hidden_id = created_products[0].id
    newest_id = created_products[-1].id
    profile_id = profile.id
    growth_id = growth.id
    await db_session.commit()

    hidden_quote = PublicStoreOrderQuoteRequest(
        items=[PublicStoreOrderItemInput(product_id=hidden_id, source_type="external", quantity=1)],
        district="Dhaka",
    )
    with pytest.raises(UnprocessableError, match="not available"):
        await dropshipper_store_service.public_quote_order(
            db_session, "a05-order-shop", hidden_quote
        )

    hidden_order = PublicStoreOrderCreateRequest(
        items=[PublicStoreOrderItemInput(product_id=hidden_id, source_type="external", quantity=1)],
        customer_name="Hidden Buyer",
        phone="01700000011",
        district="Dhaka",
        area="Mirpur",
        address="House 1",
    )
    with pytest.raises(UnprocessableError, match="not available"):
        await dropshipper_store_service.public_create_order(
            db_session, "a05-order-shop", hidden_order, idempotency_key="a05-hidden-1"
        )

    newest_quote = PublicStoreOrderQuoteRequest(
        items=[PublicStoreOrderItemInput(product_id=newest_id, source_type="external", quantity=1)],
        district="Dhaka",
    )
    with pytest.raises(UnprocessableError, match="not available"):
        await dropshipper_store_service.public_quote_order(
            db_session, "a05-order-shop", newest_quote
        )

    # Re-upgrade to Growth -> previously hidden product can now be quoted and ordered
    await db_session.refresh(superadmin)
    await dropship_subscription_service.admin_grant_subscription(
        db_session,
        profile_id=profile_id,
        payload=AdminGrantSubscriptionRequest(
            plan_id=growth_id, duration_days=30, reason="Re-upgrade restores hidden products"
        ),
        actor=superadmin,
    )
    restored_quote = await dropshipper_store_service.public_quote_order(
        db_session, "a05-order-shop", hidden_quote
    )
    assert restored_quote.subtotal == 600
    restored_newest = await dropshipper_store_service.public_quote_order(
        db_session, "a05-order-shop", newest_quote
    )
    assert restored_newest.subtotal == 600
    restored_order = await dropshipper_store_service.public_create_order(
        db_session, "a05-order-shop", hidden_order, idempotency_key="a05-restored-1"
    )
    assert restored_order.order_number


async def test_b13_multi_item_external_order_rolls_back_earlier_stock_decrement(
    client,
    db_session: AsyncSession,
) -> None:
    from datetime import timedelta

    from sqlalchemy import select

    from app.models.dropshipper_hybrid import DropshipperExternalProduct
    from app.models.dropshipper_store import DropshipperStore
    from app.models.dropshipper_subscription import (
        BillingCycle,
        DropshipperPlan,
        DropshipperSubscription,
        SubscriptionStatus,
    )
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus

    partner = User(
        email="b13-rollback@example.com",
        full_name="B13 Rollback Partner",
        password_hash=hash_password("partner-pass-1234"),
        role=UserRole.DROPSHIPPER,
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="B13 Rollback Shop",
        shop_slug="b13-rollback-shop",
        shop_phone="01700000013",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()
    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="b13-rollback-shop",
        is_published=True,
        template_id="modern_tech",
    )
    db_session.add(store)
    await db_session.flush()

    item1 = DropshipperExternalProduct(
        dropshipper_id=partner.id,
        store_id=store.id,
        title="Available Item",
        slug="available-item",
        price=500,
        stock=3,
        is_active=True,
    )
    item2 = DropshipperExternalProduct(
        dropshipper_id=partner.id,
        store_id=store.id,
        title="Out Of Stock Item",
        slug="out-of-stock-item",
        price=700,
        stock=0,
        is_active=True,
    )
    db_session.add_all([item1, item2])
    await db_session.flush()
    item1_id = item1.id
    item2_id = item2.id

    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth is not None
    now = datetime.now(UTC)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=partner.id,
            plan_id=growth.id,
            billing_cycle=BillingCycle.MONTHLY.value,
            status=SubscriptionStatus.ACTIVE.value,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
    )
    await db_session.commit()

    # Exercise the real HTTP request/session dependency path (no manual db_session.rollback()).
    res = await client.post(
        "/api/v1/public/stores/b13-rollback-shop/orders",
        headers={"Idempotency-Key": "b13-rollback-http-1"},
        json={
            "items": [
                {"product_id": str(item1_id), "source_type": "external", "quantity": 2},
                {"product_id": str(item2_id), "source_type": "external", "quantity": 1},
            ],
            "customer_name": "Buyer Rollback",
            "phone": "01700000014",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "Road 4",
        },
    )
    assert res.status_code == 409, res.text
    assert res.json()["error"]["code"] == "out_of_stock"

    # Expire session cache so we read committed DB state; item1 stock must still be 3.
    db_session.expire_all()
    fresh_stock = await db_session.scalar(
        select(DropshipperExternalProduct.stock).where(DropshipperExternalProduct.id == item1_id)
    )
    assert fresh_stock == 3
