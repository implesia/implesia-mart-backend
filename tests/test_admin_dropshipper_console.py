"""Tests for the Admin Dropshipper Management Console (RBAC, KPIs, tabs, reports, .xlsx)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperPlanPaymentRequest,
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
)
from app.models.dropshipping import (
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTopupRequest,
    DropshipperWalletTransaction,
    WalletBucket,
    WalletEntryType,
)
from app.models.order import Order, OrderItem, OrderOrigin, OrderStatus
from app.models.product import Product
from app.models.user import User, UserRole


async def _login_headers(
    client: AsyncClient, user: User, password: str = "Pass1234!"
) -> dict[str, str]:
    if user.role in (UserRole.SUPERADMIN.value, UserRole.EDITOR.value, UserRole.VIEWER.value):
        res = await client.post(
            "/api/v1/auth/login", json={"email": user.email, "password": password}
        )
    else:
        res = await client.post(
            "/api/v1/customer/auth/login",
            json={"identifier": user.email or user.phone, "password": password},
        )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _seed_console_fixtures(
    db: AsyncSession, *, suffix: str
) -> dict[str, object]:
    now = datetime.now(UTC)

    admin = User(
        email=f"console-admin-{suffix}@implesia.com",
        full_name="Console Superadmin",
        role=UserRole.SUPERADMIN.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    partner_u1 = User(
        email=f"console-p1-{suffix}@implesia.com",
        phone=f"01711{uuid.uuid4().hex[:6]}",
        full_name="Partner One",
        role=UserRole.DROPSHIPPER.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    partner_u2 = User(
        email=f"console-p2-{suffix}@implesia.com",
        phone=f"01722{uuid.uuid4().hex[:6]}",
        full_name="Partner Two",
        role=UserRole.DROPSHIPPER.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    db.add_all([admin, partner_u1, partner_u2])
    await db.flush()

    prof1 = DropshipperProfile(
        user_id=partner_u1.id,
        status=DropshipperStatus.APPROVED.value,
        tier="trusted",
        shop_slug=f"alpha-{suffix}",
        shop_name=f"Alpha Gadgets {suffix}",
        shop_phone="01811112222",
        payout_method="bkash",
        payout_account_number="01811112222",
        payout_account_name="Partner One",
        pending_balance=400,
        available_balance=1200,
        locked_withdrawal_balance=300,
        total_earned=3500,
        total_withdrawn=1000,
    )
    prof2 = DropshipperProfile(
        user_id=partner_u2.id,
        status=DropshipperStatus.PENDING.value,
        tier="new",
        shop_slug=f"beta-{suffix}",
        shop_name=f"Beta Store {suffix}",
        shop_phone="01833334444",
        payout_method="nagad",
        payout_account_number="01833334444",
        payout_account_name="Partner Two",
    )
    db.add_all([prof1, prof2])
    await db.flush()

    growth = DropshipperPlan(
        slug=f"growth-{suffix}",
        name="Growth Pro",
        monthly_price=990,
        yearly_price=9900,
        is_active=True,
        sort_order=2,
    )
    starter = DropshipperPlan(
        slug=f"starter-{suffix}",
        name="Starter Free",
        monthly_price=0,
        yearly_price=0,
        is_active=True,
        sort_order=1,
    )
    db.add_all([starter, growth])
    await db.flush()

    # Partner 1: active paid subscription expiring in 5 days
    sub1 = DropshipperSubscription(
        dropshipper_id=partner_u1.id,
        plan_id=growth.id,
        billing_cycle="monthly",
        status="active",
        auto_renew=True,
        current_period_start=now - timedelta(days=25),
        current_period_end=now + timedelta(days=5),
        grace_ends_at=now + timedelta(days=8),
        order_hold_active=False,
    )
    # Partner 2: on hold (expired + hold active)
    sub2 = DropshipperSubscription(
        dropshipper_id=partner_u2.id,
        plan_id=growth.id,
        billing_cycle="monthly",
        status="expired",
        auto_renew=False,
        current_period_start=now - timedelta(days=40),
        current_period_end=now - timedelta(days=10),
        grace_ends_at=now - timedelta(days=7),
        order_hold_active=True,
    )
    db.add_all([sub1, sub2])

    pay1 = DropshipperPlanPaymentRequest(
        dropshipper_id=partner_u1.id,
        plan_id=growth.id,
        billing_cycle="monthly",
        amount=990,
        payment_method="bkash",
        sender_number="01811112222",
        transaction_id=f"TRX-{suffix}-01",
        status="approved",
        processed_by=admin.id,
        processed_at=now - timedelta(days=25),
    )
    pay2 = DropshipperPlanPaymentRequest(
        dropshipper_id=partner_u2.id,
        plan_id=growth.id,
        billing_cycle="monthly",
        amount=990,
        payment_method="bkash",
        sender_number="01833334444",
        transaction_id=f"TRX-{suffix}-02",
        status="pending",
    )
    db.add_all([pay1, pay2])
    await db.flush()

    db.add(
        DropshipperSubscriptionPeriod(
            dropshipper_id=partner_u1.id,
            plan_id=growth.id,
            plan_slug=growth.slug,
            plan_name=growth.name,
            billing_cycle="monthly",
            amount=990,
            source="manual_payment",
            payment_method="bkash",
            transaction_id=f"TRX-{suffix}-01",
            payment_request_id=pay1.id,
            started_at=now - timedelta(days=25),
            ends_at=now + timedelta(days=5),
            status="active",
            granted_by=admin.id,
        )
    )

    # Queues: 1 pending payout, 1 pending topup, 1 admin adjustment
    db.add(
        DropshipperPayoutRequest(
            dropshipper_id=partner_u1.id,
            amount=500,
            status="pending",
            payout_method="bkash",
            payout_account_number="01811112222",
            payout_account_name="Partner One",
        )
    )
    db.add(
        DropshipperTopupRequest(
            dropshipper_id=partner_u1.id,
            amount=300,
            status="pending",
            payment_method="bkash",
            sender_number="01811112222",
            transaction_id=f"TOP-{suffix}-01",
        )
    )
    db.add(
        DropshipperWalletTransaction(
            dropshipper_id=partner_u1.id,
            entry_type=WalletEntryType.ADMIN_ADJUSTMENT.value,
            balance_bucket=WalletBucket.AVAILABLE.value,
            amount=250,
            idempotency_key=f"adj-{suffix}-{uuid.uuid4().hex[:8]}",
            note="Bonus credit",
        )
    )

    product = Product(
        slug=f"console-earbuds-{suffix}",
        title="Console Earbuds Pro",
        category="gadget",
        status="available",
        price=1200,
        dropship_price=800,
        allow_dropshipping=True,
        quantity=40,
        published=True,
        content={},
    )
    db.add(product)
    await db.flush()

    # 4 orders for Partner 1: 1 delivered (storefront), 1 cancelled (offline),
    # 1 returned/RTO (storefront), 1 awaiting partner (storefront)
    o_deliv = Order(
        number=f"IM-CD1-{uuid.uuid4().hex[:5].upper()}",
        source="cart",
        origin=OrderOrigin.ONLINE.value,
        status=OrderStatus.DELIVERED.value,
        dropshipper_id=partner_u1.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="sent_to_implesia",
        customer_name="Buyer 1",
        phone="01710000001",
        district="Dhaka",
        area="Mirpur",
        address="Road 1",
        delivery_zone="inside",
        subtotal=1200,
        shipping=60,
        total=1260,
        dropship_profit_amount=400,
        created_at=now,
    )
    o_cancel = Order(
        number=f"IM-CC2-{uuid.uuid4().hex[:5].upper()}",
        source="cart",
        origin=OrderOrigin.OFFLINE.value,
        status=OrderStatus.CANCELLED.value,
        dropshipper_id=partner_u1.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="pending_partner",
        customer_name="Buyer 2",
        phone="01710000002",
        district="Dhaka",
        area="Uttara",
        address="Road 2",
        delivery_zone="inside",
        subtotal=1200,
        shipping=60,
        total=1260,
        created_at=now,
    )
    o_rto = Order(
        number=f"IM-CR3-{uuid.uuid4().hex[:5].upper()}",
        source="cart",
        origin=OrderOrigin.ONLINE.value,
        status=OrderStatus.RETURNED.value,
        dropshipper_id=partner_u1.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="sent_to_implesia",
        customer_name="Buyer 3",
        phone="01710000003",
        district="Dhaka",
        area="Banani",
        address="Road 3",
        delivery_zone="inside",
        subtotal=1200,
        shipping=60,
        total=1260,
        created_at=now,
    )
    o_wait = Order(
        number=f"IM-CW4-{uuid.uuid4().hex[:5].upper()}",
        source="cart",
        origin=OrderOrigin.ONLINE.value,
        status=OrderStatus.NEW.value,
        dropshipper_id=partner_u1.id,
        fulfillment_owner="partner",
        partner_fulfillment_status="pending_partner",
        customer_name="Buyer 4",
        phone="01710000004",
        district="Dhaka",
        area="Dhanmondi",
        address="Road 4",
        delivery_zone="inside",
        subtotal=2400,
        shipping=60,
        total=2460,
        created_at=now,
    )
    db.add_all([o_deliv, o_cancel, o_rto, o_wait])
    await db.flush()

    db.add(
        OrderItem(
            order_id=o_deliv.id,
            product_id=product.id,
            title=product.title,
            slug=product.slug,
            sku="SKU-CE1",
            unit_price=1200,
            quantity=2,
            line_total=2400,
        )
    )
    await db.commit()

    return {
        "admin": admin,
        "partner_u1": partner_u1,
        "prof1_id": prof1.id,
        "growth_slug": growth.slug,
    }


@pytest.mark.asyncio
async def test_console_rbac_blocks_unauthenticated_and_dropshipper(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    fx = await _seed_console_fixtures(db_session, suffix="rbac")
    partner_u1: User = fx["partner_u1"]  # type: ignore[assignment]
    prof1_id: uuid.UUID = fx["prof1_id"]  # type: ignore[assignment]

    endpoints = [
        "/api/v1/admin/dropshipping/console/overview",
        "/api/v1/admin/dropshipping/console/subscriptions/overview",
        "/api/v1/admin/dropshipping/console/subscriptions",
        "/api/v1/admin/dropshipping/console/subscriptions/export.xlsx",
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/orders",
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/subscription",
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/wallet",
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/notes",
        "/api/v1/admin/dropshipping/console/events",
        "/api/v1/admin/dropshipping/console/reports/performance",
        "/api/v1/admin/dropshipping/console/reports/inventory-demand",
    ]
    for path in endpoints:
        r_anon = await client.get(path)
        assert r_anon.status_code == 401, f"Expected 401 for {path}, got {r_anon.status_code}"

    partner_hdr = await _login_headers(client, partner_u1)
    for path in endpoints:
        r_ds = await client.get(path, headers=partner_hdr)
        assert r_ds.status_code == 403, f"Expected 403 for {path}, got {r_ds.status_code}"


@pytest.mark.asyncio
async def test_console_overview_subscriptions_partner_tabs_and_xlsx_exports(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    fx = await _seed_console_fixtures(db_session, suffix="full")
    admin: User = fx["admin"]  # type: ignore[assignment]
    prof1_id: uuid.UUID = fx["prof1_id"]  # type: ignore[assignment]
    growth_slug: str = fx["growth_slug"]  # type: ignore[assignment]
    hdr = await _login_headers(client, admin)

    # 1. Overview KPIs
    r_ov = await client.get("/api/v1/admin/dropshipping/console/overview", headers=hdr)
    assert r_ov.status_code == 200, r_ov.text
    ov = r_ov.json()
    assert ov["total_partners"] >= 2
    assert ov["partners_on_hold"] >= 1
    assert ov["pending_payouts_count"] >= 1
    assert ov["pending_topups_count"] >= 1
    assert ov["pending_plan_payments_count"] >= 1
    assert ov["orders_awaiting_partner"] >= 1
    assert ov["subscriptions_expiring_7d"] >= 1
    assert ov["rto_orders_count"] >= 1

    # 2. Subscriptions Overview + Expiring 7d Filter + Excel Export
    r_sub_ov = await client.get(
        "/api/v1/admin/dropshipping/console/subscriptions/overview", headers=hdr
    )
    assert r_sub_ov.status_code == 200, r_sub_ov.text
    sub_ov = r_sub_ov.json()
    assert sub_ov["active_paid_total"] >= 1
    assert sub_ov["on_hold_count"] >= 1
    assert sub_ov["mrr_estimate"] >= 990
    assert len(sub_ov["revenue_by_month"]) >= 1

    r_exp7 = await client.get(
        "/api/v1/admin/dropshipping/console/subscriptions?expiring_in_days=7&sort_by=period_end&sort_dir=asc",
        headers=hdr,
    )
    assert r_exp7.status_code == 200
    exp_items = r_exp7.json()["items"]
    assert len(exp_items) >= 1
    assert any(
        i["shop_name"] == "Alpha Gadgets full" and i["days_remaining"] <= 7 for i in exp_items
    )

    # 3. Partner Orders Tab (counts & rates match fixtures: 4 received, 1 deliv, 1 cancel, 1 rto)
    r_ord = await client.get(
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/orders", headers=hdr
    )
    assert r_ord.status_code == 200, r_ord.text
    ord_data = r_ord.json()
    m = ord_data["metrics"]
    assert m["received"] == 4
    assert m["delivered"] == 1
    assert m["cancelled"] == 1
    assert m["returned"] == 1
    assert m["delivery_rate"] == 25.0
    assert m["cancel_rate"] == 25.0
    assert m["rto_rate"] == 25.0
    assert m["by_source"]["storefront"] == 2
    assert m["by_source"]["offline"] == 1
    assert m["by_source"]["external"] == 1

    # 4. Partner Subscription Tab + Grant Plan + Notes + Wallet + Events
    r_psub = await client.get(
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/subscription", headers=hdr
    )
    assert r_psub.status_code == 200
    assert r_psub.json()["plan_slug"] == growth_slug
    assert len(r_psub.json()["history"]) >= 1

    r_grant = await client.post(
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/grant-plan",
        json={
            "plan_slug": growth_slug,
            "billing_cycle": "monthly",
            "duration_days": 45,
            "reason": "VIP loyalty bonus",
        },
        headers=hdr,
    )
    assert r_grant.status_code == 200, r_grant.text
    assert r_grant.json()["days_remaining"] >= 44
    assert len(r_grant.json()["history"]) >= 2

    r_note = await client.post(
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/notes",
        json={"body": "Verified warehouse pickup schedule with partner."},
        headers=hdr,
    )
    assert r_note.status_code == 200, r_note.text

    r_notes = await client.get(
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/notes", headers=hdr
    )
    assert r_notes.status_code == 200
    assert r_notes.json()["total"] == 1

    r_wallet = await client.get(
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/wallet", headers=hdr
    )
    assert r_wallet.status_code == 200
    assert r_wallet.json()["available_balance"] == 1200
    assert len(r_wallet.json()["ledger"]) >= 1

    r_ev = await client.get("/api/v1/admin/dropshipping/console/events", headers=hdr)
    assert r_ev.status_code == 200
    assert any(e["event_type"] == "plan_granted" for e in r_ev.json()["items"])
    assert any(e["event_type"] == "admin_note_added" for e in r_ev.json()["items"])

    # 5. Reports + All .xlsx Exports open cleanly in openpyxl
    for export_path in (
        "/api/v1/admin/dropshipping/console/subscriptions/export.xlsx",
        "/api/v1/admin/dropshipping/console/partners/export.xlsx",
        f"/api/v1/admin/dropshipping/console/partners/{prof1_id}/orders/export.xlsx",
        "/api/v1/admin/dropshipping/console/events/export.xlsx",
        "/api/v1/admin/dropshipping/console/wallet-adjustments/export.xlsx",
        "/api/v1/admin/dropshipping/console/reports/performance/export.xlsx",
        "/api/v1/admin/dropshipping/console/reports/inventory-demand/export.xlsx",
    ):
        rx = await client.get(export_path, headers=hdr)
        assert rx.status_code == 200, f"Export failed for {export_path}: {rx.text}"
        wb = load_workbook(BytesIO(rx.content))
        ws = wb.active
        assert ws is not None
        assert ws.max_row >= 1
