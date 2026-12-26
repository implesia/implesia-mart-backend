"""Targeted tests for Phase 2: subscriptions, reports reconciliation & customer address book."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import (
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
    SubscriptionPeriodStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperReferralReward,
    DropshipperStatus,
)
from app.models.order import Order, OrderItem, OrderStatus
from app.models.user import User
from app.services import admin_dropshipper_console_service, dropship_referral_service
from tests.helpers_kyc import upload_test_nid_tokens
from tests.test_products import _create


def test_migration_0168_upgrade_downgrade_upgrade() -> None:
    mig_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0168_customer_addresses.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0168_customer_addresses", mig_path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id TEXT PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        tables = set(sa.inspect(conn).get_table_names())
        assert "customer_addresses" in tables
        cols = {c["name"] for c in sa.inspect(conn).get_columns("customer_addresses")}
        expected_cols = {
            "id",
            "user_id",
            "label",
            "recipient_name",
            "phone",
            "district",
            "area",
            "address",
            "is_default",
        }
        assert expected_cols <= cols

        with Operations.context(MigrationContext.configure(conn)):
            mig.downgrade()
        assert "customer_addresses" not in set(sa.inspect(conn).get_table_names())

        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        assert "customer_addresses" in set(sa.inspect(conn).get_table_names())


async def test_subscription_upgrade_supersedes_old_period_applies_proration_and_logs_summary(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Upgrade Partner",
            "phone": "01766001101",
            "email": "upgrade.p2@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    nid_tokens = await upload_test_nid_tokens(client, headers)
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": "Upgrade P2 Shop",
            "shop_phone": "01766001101",
            "nid_number": "1234567890",
            **nid_tokens,
            "payout_method": "bkash",
            "payout_account_number": "01766001101",
            "payout_account_name": "Upgrade Partner",
            "policy_accepted": True,
        },
    )
    assert applied.status_code == 201, applied.text
    profile_id = applied.json()["id"]
    appr = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/approve",
        headers=auth_headers,
    )
    assert appr.status_code == 200, appr.text

    # Fund wallet with ৳2,000
    profile = await db_session.get(DropshipperProfile, uuid.UUID(profile_id))
    assert profile is not None
    profile.available_balance = 2000
    user_id = profile.user_id
    await db_session.commit()

    plans_res = await client.get("/api/v1/dropshipper/billing/plans", headers=headers)
    assert plans_res.status_code == 200
    plans = {p["slug"]: p for p in plans_res.json()["items"]}
    growth = plans["growth"]
    business = plans["business"]

    # Subscribe to Growth monthly
    sub_g = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": f"sub-g-{uuid.uuid4()}"},
        json={"plan_id": growth["id"], "billing_cycle": "monthly"},
    )
    assert sub_g.status_code == 200, sub_g.text

    # Simulate 15 days elapsed out of 30 days on Growth
    sub_row = await db_session.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user_id)
    )
    assert sub_row is not None
    now = datetime.now(UTC)
    sub_row.current_period_start = now - timedelta(days=15)
    sub_row.current_period_end = now + timedelta(days=15)
    await db_session.commit()

    # Quote upgrade Growth -> Business
    quote_res = await client.get(
        "/api/v1/dropshipper/billing/upgrade-quote",
        headers=headers,
        params={"plan_id": business["id"], "billing_cycle": "monthly"},
    )
    assert quote_res.status_code == 200, quote_res.text
    quote = quote_res.json()
    assert quote["is_upgrade"] is True
    assert quote["remaining_days"] == 15
    assert quote["total_days"] == 30
    assert quote["credit_amount"] > 0
    assert quote["prorated_price"] == quote["full_price"] - quote["credit_amount"]

    bal_before = quote["available_balance"]
    sub_b = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": f"sub-b-{uuid.uuid4()}"},
        json={"plan_id": business["id"], "billing_cycle": "monthly"},
    )
    assert sub_b.status_code == 200, sub_b.text

    # Wallet deducted by prorated_price (not full_price)
    await db_session.refresh(profile)
    assert profile.available_balance == bal_before - quote["prorated_price"]

    # Exactly ONE period is active; the Growth period is superseded
    periods = list(
        (
            await db_session.scalars(
                select(DropshipperSubscriptionPeriod)
                .where(DropshipperSubscriptionPeriod.dropshipper_id == user_id)
                .order_by(DropshipperSubscriptionPeriod.created_at.asc())
            )
        ).all()
    )
    assert len(periods) == 2
    assert periods[0].status == SubscriptionPeriodStatus.SUPERSEDED.value
    assert periods[1].status == SubscriptionPeriodStatus.ACTIVE.value

    # Activity Log contains non-empty summary for plan upgrade
    events = await admin_dropshipper_console_service.list_events(
        db_session, profile_id=uuid.UUID(profile_id)
    )
    plan_events = [
        e
        for e in events.items
        if e.event_type in ("plan_purchased", "plan_activated", "plan_changed")
    ]
    assert len(plan_events) >= 2
    assert all(bool(e.summary.strip()) for e in plan_events)


async def test_referral_plan_bonus_uses_half_up_rounding(
    db_session: AsyncSession,
    client: AsyncClient,
) -> None:
    # Referrer & referee
    r1 = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Ref Rounder",
            "phone": "01766002201",
            "email": "ref.round@example.com",
            "password": "Password123!",
        },
    )
    assert r1.status_code == 201
    r2 = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Referee Rounder",
            "phone": "01766002202",
            "email": "referee.round@example.com",
            "password": "Password123!",
        },
    )
    assert r2.status_code == 201
    u1 = await db_session.scalar(select(User).where(User.phone == "01766002201"))
    u2 = await db_session.scalar(select(User).where(User.phone == "01766002202"))
    assert u1 is not None and u2 is not None

    db_session.add(
        DropshipperProfile(
            user_id=u1.id,
            status=DropshipperStatus.APPROVED.value,
            shop_slug="ref-rounder",
            shop_name="Ref Rounder Shop",
            shop_phone="01766002201",
            nid_number="1111111111",
            nid_number_normalized="1111111111",
            payout_method="bkash",
            payout_account_number="01766002201",
            payout_account_name="Ref Rounder",
            referral_code="REF-ROUND",
        )
    )
    db_session.add(
        DropshipperProfile(
            user_id=u2.id,
            status=DropshipperStatus.APPROVED.value,
            shop_slug="referee-rounder",
            shop_name="Referee Rounder Shop",
            shop_phone="01766002202",
            nid_number="2222222222",
            nid_number_normalized="2222222222",
            payout_method="bkash",
            payout_account_number="01766002202",
            payout_account_name="Referee Rounder",
            referred_by_id=u1.id,
        )
    )
    await db_session.commit()

    # ৳499 * 20% = 99.80 -> ROUND_HALF_UP = ৳100 (not floor ৳99)
    credited = await dropship_referral_service.maybe_credit_first_paid_plan(
        db_session,
        referee_user_id=u2.id,
        paid_amount=499,
        billing_cycle="monthly",
        trigger_ref="test-round-499",
    )
    await db_session.commit()
    assert credited is True
    reward = await db_session.scalar(
        select(DropshipperReferralReward).where(DropshipperReferralReward.referee_id == u2.id)
    )
    assert reward is not None
    assert reward.amount_bdt == 100


async def test_reports_reconciliation_and_partner_performance_delivered_only(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Create tracked product with quantity 15 and cost 500 (no explicit opening movement)
    prod = await _create(
        client, auth_headers, price=1000, cost_price=500, quantity=15, title="Reconcile Kettle"
    )
    prod_id = uuid.UUID(prod["id"])

    # Create a dropshipper user/profile
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Perf Partner",
            "phone": "01766003301",
            "email": "perf.p2@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    ds_user = await db_session.scalar(select(User).where(User.phone == "01766003301"))
    assert ds_user is not None
    ds_profile = DropshipperProfile(
        user_id=ds_user.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug="perf-p2-shop",
        shop_name="Perf P2 Shop",
        shop_phone="01766003301",
        nid_number="3333333333",
        nid_number_normalized="3333333333",
        payout_method="bkash",
        payout_account_number="01766003301",
        payout_account_name="Perf Partner",
    )
    db_session.add(ds_profile)
    now = datetime.now(UTC)

    # Delivered dropship order: retail 1200, wholesale 750 + fee 50 -> Implesia net merch = 800
    delivered_order = Order(
        number=f"IM-RECON-{uuid.uuid4().hex[:6]}",
        dropshipper_id=ds_user.id,
        status=OrderStatus.DELIVERED.value,
        source="direct",
        origin="online",
        channel="dropship",
        payment_method="cod",
        customer_name="Cust 1",
        phone="01700001111",
        district="Dhaka",
        area="Mirpur",
        address="House 1",
        delivery_zone="inside",
        subtotal=1200,
        shipping=0,
        total=1200,
        dropship_wholesale_total=750,
        dropship_platform_fee=50,
        delivered_at=now,
    )
    delivered_order.items.append(
        OrderItem(
            product_id=prod_id,
            title="Reconcile Kettle",
            slug=prod["slug"],
            unit_price=1200,
            unit_cost=Decimal("500.00"),
            quantity=1,
            line_total=1200,
        )
    )
    # 1 non-delivered (confirmed) order that MUST NOT count in Partner Performance delivered revenue
    pending_order = Order(
        number=f"IM-PEND-{uuid.uuid4().hex[:6]}",
        dropshipper_id=ds_user.id,
        status=OrderStatus.CONFIRMED.value,
        source="direct",
        origin="online",
        channel="dropship",
        payment_method="cod",
        customer_name="Cust 2",
        phone="01700002222",
        district="Dhaka",
        area="Mirpur",
        address="House 2",
        delivery_zone="inside",
        subtotal=900,
        shipping=0,
        total=900,
    )
    db_session.add_all([delivered_order, pending_order])
    await db_session.commit()

    today_str = now.date().isoformat()
    pl_res = await client.get(
        "/api/v1/admin/reports/profit-loss",
        headers=auth_headers,
        params={"from": today_str, "to": today_str},
    )
    assert pl_res.status_code == 200, pl_res.text
    pl = pl_res.json()

    prod_res = await client.get(
        "/api/v1/admin/reports/products",
        headers=auth_headers,
        params={"from": today_str, "to": today_str, "product_id": str(prod_id)},
    )
    assert prod_res.status_code == 200, prod_res.text
    prod_row = prod_res.json()["items"][0]
    # Products report revenue (800) & profit (300) match P&L (not inflated retail 1200 / 700)
    assert prod_row["revenue"] == 800
    assert Decimal(str(prod_row["profit"])) == Decimal("300.00")
    assert pl["net_realized_sales"] == 800
    assert Decimal(str(pl["gross_profit"])) == Decimal("300.00")

    # Channel report net_sales matches P&L net_realized_sales
    ch_res = await client.get(
        "/api/v1/admin/reports/channels",
        headers=auth_headers,
        params={"from": today_str, "to": today_str},
    )
    assert ch_res.status_code == 200, ch_res.text
    ch_sum = sum(item["net_sales"] for item in ch_res.json()["channels"])
    assert ch_sum == pl["net_realized_sales"]

    # Inventory ledger closing reconciles with live Product.quantity (15)
    mov_res = await client.get(
        "/api/v1/admin/reports/movements",
        headers=auth_headers,
        params={"from": today_str, "to": today_str, "product_id": str(prod_id)},
    )
    assert mov_res.status_code == 200, mov_res.text
    assert mov_res.json()["closing"] == 15

    # Partner Performance delivered revenue excludes confirmed non-delivered order (1200, not 2100)
    perf_res = await client.get(
        "/api/v1/admin/dropshipping/console/reports/performance",
        headers=auth_headers,
    )
    assert perf_res.status_code == 200, perf_res.text
    perf_row = next(r for r in perf_res.json()["items"] if r["shop_name"] == "Perf P2 Shop")
    assert perf_row["gross_revenue"] == 1200
    assert perf_row["orders_delivered"] == 1


async def test_customer_multi_address_book_crud_and_default_sync(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Addr Customer",
            "phone": "01766004401",
            "email": "addr.p2@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # Add first address -> automatically default
    a1 = await client.post(
        "/api/v1/customer/addresses",
        headers=headers,
        json={
            "label": "Home",
            "recipient_name": "Addr Customer",
            "phone": "01766004401",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "House 12, Road 4",
        },
    )
    assert a1.status_code == 201, a1.text
    assert a1.json()["is_default"] is True

    # Add second address (Office)
    a2 = await client.post(
        "/api/v1/customer/addresses",
        headers=headers,
        json={
            "label": "Office",
            "recipient_name": "Addr Customer",
            "phone": "01766004401",
            "district": "Dhaka",
            "area": "Banani",
            "address": "Tower 9, Kemal Ataturk Ave",
            "is_default": False,
        },
    )
    assert a2.status_code == 201, a2.text
    assert a2.json()["is_default"] is False

    # Set Office as default -> syncs User profile address too
    set_def = await client.post(
        f"/api/v1/customer/addresses/{a2.json()['id']}/default",
        headers=headers,
    )
    assert set_def.status_code == 200, set_def.text
    assert set_def.json()["is_default"] is True

    prof = await client.get("/api/v1/customer/profile", headers=headers)
    assert prof.status_code == 200
    assert prof.json()["area"] == "Banani"

    # Edit Office address
    upd = await client.patch(
        f"/api/v1/customer/addresses/{a2.json()['id']}",
        headers=headers,
        json={"area": "Gulshan 2"},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["area"] == "Gulshan 2"

    # Delete default address -> remaining Home address promoted to default
    deleted = await client.delete(
        f"/api/v1/customer/addresses/{a2.json()['id']}",
        headers=headers,
    )
    assert deleted.status_code == 204
    listed = await client.get("/api/v1/customer/addresses", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    assert listed.json()["items"][0]["id"] == a1.json()["id"]
    assert listed.json()["items"][0]["is_default"] is True
