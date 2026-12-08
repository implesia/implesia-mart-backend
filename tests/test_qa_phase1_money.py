"""QA Fix Phase 1 — Money and payments integrity tests (A-01, A-02, A-16, B-01, A-15)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    DropshippingSettings,
    WalletEntryType,
)
from app.models.user import User, UserRole
from app.schemas.user import UserCreate
from app.services import dropship_subscription_service, user_service
from tests.conftest import TEST_PASSWORD


async def _seed_partner(
    db: AsyncSession,
    client: AsyncClient,
    *,
    email: str,
    phone: str = "01700000001",
    available_balance: int = 5000,
) -> tuple[User, DropshipperProfile, dict[str, str]]:
    ds = await db.scalar(select(DropshippingSettings).limit(1))
    if ds is None:
        ds = DropshippingSettings(
            enabled=True,
            launch_free_mode=False,
            platform_fee_percent=5,
            packaging_fee_flat=20,
            negative_wallet_limit=-500,
            rto_fixed_fee=120,
            payout_unlock_days=3,
            min_withdrawal_amount=500,
        )
        db.add(ds)
    else:
        ds.enabled = True
        ds.launch_free_mode = False
    await db.flush()

    await dropship_subscription_service.ensure_default_plans(db)

    user = await user_service.create_user(
        db,
        UserCreate(
            email=email,
            full_name="QA Partner",
            password=TEST_PASSWORD,
            role=UserRole.DROPSHIPPER,
        ),
    )
    user.phone = phone
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name=f"QA Shop {uuid.uuid4().hex[:6]}",
        shop_slug=f"qa-shop-{uuid.uuid4().hex[:8]}",
        shop_phone=phone,
        payout_method="bkash",
        payout_account_number=phone,
        status=DropshipperStatus.APPROVED.value,
        available_balance=available_balance,
    )
    db.add(profile)
    await db.commit()

    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    return user, profile, headers


async def _get_plan(db: AsyncSession, slug: str) -> DropshipperPlan:
    plan = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == slug))
    assert plan is not None
    return plan


@pytest.mark.asyncio
async def test_a01_early_renewal_extends_existing_period_end(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, _profile, headers = await _seed_partner(
        db_session, client, email="a01-renew@example.com", available_balance=5000
    )
    growth = await _get_plan(db_session, "growth")
    now = datetime.now(UTC)
    existing_end = now + timedelta(days=10)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=user.id,
            plan_id=growth.id,
            billing_cycle="monthly",
            status=SubscriptionStatus.ACTIVE.value,
            auto_renew=True,
            current_period_start=now - timedelta(days=20),
            current_period_end=existing_end,
            grace_ends_at=existing_end + timedelta(days=3),
        )
    )
    await db_session.commit()

    res = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": f"renew-{uuid.uuid4().hex}"},
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert res.status_code == 200, res.text
    sub = await db_session.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user.id)
    )
    assert sub is not None and sub.current_period_end is not None
    new_end = (
        sub.current_period_end.replace(tzinfo=UTC)
        if sub.current_period_end.tzinfo is None
        else sub.current_period_end
    )
    expected_end = existing_end + timedelta(days=30)
    assert abs((new_end - expected_end).total_seconds()) < 5


@pytest.mark.asyncio
async def test_a01_wallet_subscribe_idempotency_key_deduplicates(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, _profile, headers = await _seed_partner(
        db_session, client, email="a01-idem@example.com", available_balance=5000
    )
    growth = await _get_plan(db_session, "growth")
    idem_key = f"click-{uuid.uuid4().hex}"

    r1 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": idem_key},
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r1.status_code == 200, r1.text

    r2 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": idem_key},
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r2.status_code == 200, r2.text

    debit_count = int(
        await db_session.scalar(
            select(func.count(DropshipperWalletTransaction.id)).where(
                DropshipperWalletTransaction.dropshipper_id == user.id,
                DropshipperWalletTransaction.entry_type
                == WalletEntryType.SUBSCRIPTION_PAYMENT.value,
            )
        )
        or 0
    )
    period_count = int(
        await db_session.scalar(
            select(func.count(DropshipperSubscriptionPeriod.id)).where(
                DropshipperSubscriptionPeriod.dropshipper_id == user.id,
            )
        )
        or 0
    )
    assert debit_count == 1
    assert period_count == 1
    profile = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    assert profile is not None
    assert profile.available_balance == 5000 - growth.monthly_price


@pytest.mark.asyncio
async def test_a01_wallet_subscribe_without_header_blocks_repeat_within_60s(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, _profile, headers = await _seed_partner(
        db_session, client, email="a01-nohdr@example.com", available_balance=5000
    )
    user_id = user.id
    growth = await _get_plan(db_session, "growth")

    r1 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers=headers,
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r1.status_code == 200, r1.text

    r2 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers=headers,
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["error"]["code"] == "duplicate_subscription_attempt"

    debit_count = int(
        await db_session.scalar(
            select(func.count(DropshipperWalletTransaction.id)).where(
                DropshipperWalletTransaction.dropshipper_id == user_id,
                DropshipperWalletTransaction.entry_type
                == WalletEntryType.SUBSCRIPTION_PAYMENT.value,
            )
        )
        or 0
    )
    assert debit_count == 1


@pytest.mark.asyncio
async def test_a02_duplicate_trx_id_rejected_same_table_and_cross_table(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    _user, _profile, headers = await _seed_partner(
        db_session, client, email="a02-dup@example.com", available_balance=100
    )
    growth = await _get_plan(db_session, "growth")
    growth_id = str(growth.id)

    # 1. First top-up succeeds
    r1 = await client.post(
        "/api/v1/dropshipper/topups",
        headers=headers,
        json={
            "amount": 500,
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "QATEST001",
        },
    )
    assert r1.status_code == 201, r1.text

    # 2. Second top-up with lowercase + spaces variant is rejected (409 duplicate_trx_id)
    r2 = await client.post(
        "/api/v1/dropshipper/topups",
        headers=headers,
        json={
            "amount": 500,
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": " qatest 001 ",
        },
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["error"]["code"] == "duplicate_trx_id"

    # 3. Cross-table manual plan payment with same TrxID is also rejected (409 duplicate_trx_id)
    r3 = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        headers=headers,
        json={
            "plan_id": growth_id,
            "billing_cycle": "monthly",
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "QATEST001",
        },
    )
    assert r3.status_code == 409, r3.text
    assert r3.json()["error"]["code"] == "duplicate_trx_id"


@pytest.mark.asyncio
async def test_a02_rejected_trx_id_can_be_reused(
    db_session: AsyncSession, client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    _user, _profile, headers = await _seed_partner(
        db_session, client, email="a02-reject@example.com", available_balance=100
    )
    r1 = await client.post(
        "/api/v1/dropshipper/topups",
        headers=headers,
        json={
            "amount": 500,
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "REUSE123",
        },
    )
    assert r1.status_code == 201, r1.text
    topup_id = r1.json()["id"]

    rej = await client.post(
        f"/api/v1/admin/dropshipping/topups/{topup_id}/reject",
        headers=auth_headers,
        json={"reason": "Wrong screenshot"},
    )
    assert rej.status_code == 200, rej.text

    # Reusing rejected TrxID (case/space variant) succeeds
    r2 = await client.post(
        "/api/v1/dropshipper/topups",
        headers=headers,
        json={
            "amount": 500,
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": " reuse 123 ",
        },
    )
    assert r2.status_code == 201, r2.text


@pytest.mark.asyncio
async def test_a02_topup_and_plan_payment_idempotency_key_replay(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    _user, _profile, headers = await _seed_partner(
        db_session, client, email="a02-idem@example.com", available_balance=100
    )
    growth = await _get_plan(db_session, "growth")

    topup_key = f"topup-{uuid.uuid4().hex}"
    t1 = await client.post(
        "/api/v1/dropshipper/topups",
        headers={**headers, "Idempotency-Key": topup_key},
        json={
            "amount": 500,
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "IDEMTOPUP1",
        },
    )
    assert t1.status_code == 201, t1.text
    t2 = await client.post(
        "/api/v1/dropshipper/topups",
        headers={**headers, "Idempotency-Key": topup_key},
        json={
            "amount": 500,
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "IDEMTOPUP1",
        },
    )
    assert t2.status_code == 201, t2.text
    assert t2.json()["id"] == t1.json()["id"]

    plan_key = f"plan-{uuid.uuid4().hex}"
    p1 = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        headers={**headers, "Idempotency-Key": plan_key},
        json={
            "plan_id": str(growth.id),
            "billing_cycle": "monthly",
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "IDEMPLAN1",
        },
    )
    assert p1.status_code == 201, p1.text
    p2 = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        headers={**headers, "Idempotency-Key": plan_key},
        json={
            "plan_id": str(growth.id),
            "billing_cycle": "monthly",
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "IDEMPLAN1",
        },
    )
    assert p2.status_code == 201, p2.text
    assert p2.json()["id"] == p1.json()["id"]


@pytest.mark.asyncio
async def test_a02_admin_lists_flag_legacy_duplicate_trx_id(
    db_session: AsyncSession, client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    from app.models.dropshipping import DropshipperTopupRequest, TopupRequestStatus

    user, _profile, _headers = await _seed_partner(
        db_session, client, email="a02-legacy@example.com", available_balance=100
    )
    # Seed two pre-existing duplicate top-up rows with trx_id_normalized=None
    db_session.add_all(
        [
            DropshipperTopupRequest(
                dropshipper_id=user.id,
                amount=500,
                payment_method="bkash",
                sender_number="01700000001",
                transaction_id="LEGACYDUP99",
                trx_id_normalized=None,
                status=TopupRequestStatus.PENDING.value,
            ),
            DropshipperTopupRequest(
                dropshipper_id=user.id,
                amount=500,
                payment_method="bkash",
                sender_number="01700000001",
                transaction_id=" legacy dup 99 ",
                trx_id_normalized=None,
                status=TopupRequestStatus.PENDING.value,
            ),
        ]
    )
    await db_session.commit()

    res = await client.get("/api/v1/admin/dropshipping/topups", headers=auth_headers)
    assert res.status_code == 200, res.text
    items = res.json()["items"]
    assert len(items) == 2
    assert all(item["has_duplicate_trx_id"] is True for item in items)


@pytest.mark.asyncio
async def test_a16_admin_approve_plan_payment_is_idempotent(
    db_session: AsyncSession, client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    user, _profile, headers = await _seed_partner(
        db_session, client, email="a16-approve@example.com", available_balance=100
    )
    user_id = user.id
    growth = await _get_plan(db_session, "growth")

    req = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        headers=headers,
        json={
            "plan_id": str(growth.id),
            "billing_cycle": "monthly",
            "payment_method": "bkash",
            "sender_number": "01700000001",
            "transaction_id": "A16TRX001",
        },
    )
    assert req.status_code == 201, req.text
    pay_id = req.json()["id"]

    a1 = await client.post(
        f"/api/v1/admin/dropshipping/plan-payments/{pay_id}/approve",
        headers=auth_headers,
        json={"admin_note": "Verified"},
    )
    assert a1.status_code == 200, a1.text

    # Second approve must be idempotent (200, same approved status, 1 period)
    a2 = await client.post(
        f"/api/v1/admin/dropshipping/plan-payments/{pay_id}/approve",
        headers=auth_headers,
        json={"admin_note": "Verified again"},
    )
    assert a2.status_code == 200, a2.text
    assert a2.json()["status"] == "approved"

    period_count = int(
        await db_session.scalar(
            select(func.count(DropshipperSubscriptionPeriod.id)).where(
                DropshipperSubscriptionPeriod.dropshipper_id == user_id
            )
        )
        or 0
    )
    assert period_count == 1


@pytest.mark.asyncio
async def test_b01_negative_profit_rejected_on_quote_and_order(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    from app.models.order import Order
    from app.models.product import Product

    user, _profile, headers = await _seed_partner(
        db_session, client, email="b01-neg@example.com", available_balance=1000
    )
    user_id = user.id
    prod = Product(
        title="B01 Kettle",
        slug=f"b01-kettle-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    db_session.add(prod)
    await db_session.commit()
    prod_id = str(prod.id)

    # Selling = wholesale (1000) -> fees = 5% (50) + packaging (20) = 70 -> profit = -70 -> 422
    q_neg = await client.post(
        "/api/v1/dropshipper/orders/quote",
        headers=headers,
        json={
            "district": "Dhaka",
            "area": "Dhanmondi",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1000}],
        },
    )
    assert q_neg.status_code == 422, q_neg.text
    assert q_neg.json()["error"]["code"] == "negative_profit"
    assert "1070" in q_neg.json()["error"]["message"]

    o_neg = await client.post(
        "/api/v1/dropshipper/orders",
        headers={**headers, "Idempotency-Key": f"b01-neg-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Test Buyer",
            "phone": "01700000099",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "House 1, Road 2",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1000}],
        },
    )
    assert o_neg.status_code == 422, o_neg.text
    assert o_neg.json()["error"]["code"] == "negative_profit"
    order_count = int(
        await db_session.scalar(select(func.count(Order.id)).where(Order.dropshipper_id == user_id))
        or 0
    )
    assert order_count == 0

    # Valid selling price (1100) -> profit 30 + fee_breakdown present
    q_ok = await client.post(
        "/api/v1/dropshipper/orders/quote",
        headers=headers,
        json={
            "district": "Dhaka",
            "area": "Dhanmondi",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1100}],
        },
    )
    assert q_ok.status_code == 200, q_ok.text
    data = q_ok.json()
    assert data["profit_amount"] == 30
    assert data["fee_breakdown"] == {
        "platform_fee": 50,
        "packaging_fee": 20,
        "min_selling_price": 1070,
    }


@pytest.mark.asyncio
async def test_b01_delivered_credit_clamps_negative_profit(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    from app.models.order import Order, OrderStatus
    from app.services import dropship_wallet_service

    user, _profile, _headers = await _seed_partner(
        db_session, client, email="b01-clamp@example.com", available_balance=1000
    )
    user_id = user.id
    order = Order(
        number=f"IM-B01{uuid.uuid4().hex[:5].upper()}",
        source="direct",
        delivery_zone="inside_dhaka",
        status=OrderStatus.DELIVERED.value,
        dropshipper_id=user_id,
        dropship_profit_amount=-70,
        customer_name="Buyer",
        phone="01700000098",
        district="Dhaka",
        area="Dhanmondi",
        address="House 1",
        subtotal=1000,
        shipping=60,
        total=1060,
        delivered_at=datetime.now(UTC),
    )
    db_session.add(order)
    await db_session.flush()

    await dropship_wallet_service.on_dropship_order_delivered(db_session, order)
    await db_session.commit()

    profile = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user_id)
    )
    assert profile is not None
    assert profile.pending_balance == 0


@pytest.mark.asyncio
async def test_a15_profit_clawback_flag_off_and_on_idempotent(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import settings as app_settings
    from app.models.order import Order, OrderStatus
    from app.services import dropship_wallet_service

    # Case 1: Flag OFF (default) -> unlocked profit is NOT clawed back
    monkeypatch.setattr(app_settings, "dropship_profit_clawback_enabled", False, raising=False)
    u_off, _p_off, _h_off = await _seed_partner(
        db_session, client, email="a15-off@example.com", available_balance=1000
    )
    u_off_id = u_off.id
    order_off = Order(
        number=f"IM-A15O{uuid.uuid4().hex[:4].upper()}",
        source="direct",
        delivery_zone="inside_dhaka",
        status=OrderStatus.DELIVERED.value,
        dropshipper_id=u_off_id,
        dropship_profit_amount=300,
        customer_name="Buyer",
        phone="01700000091",
        district="Dhaka",
        area="Dhanmondi",
        address="House 1",
        subtotal=1300,
        shipping=60,
        total=1360,
        delivered_at=datetime.now(UTC) - timedelta(days=5),
    )
    db_session.add(order_off)
    await db_session.flush()
    await dropship_wallet_service.on_dropship_order_delivered(db_session, order_off)
    await dropship_wallet_service.settle_matured_pending_profits(db_session, u_off_id)
    await db_session.commit()

    # Now order is returned after T+3 unlock -> flag OFF -> only RTO fee (120) deducted
    await dropship_wallet_service.on_dropship_order_returned(db_session, order_off)
    await db_session.commit()
    p_off = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == u_off_id)
    )
    assert p_off is not None
    # 1000 initial + 300 unlocked - 60 RTO (order_shipping) = 1240 (no clawback)
    assert p_off.available_balance == 1240

    # Case 2: Flag ON -> unlocked profit IS clawed back once; replay does not double-debit
    monkeypatch.setattr(app_settings, "dropship_profit_clawback_enabled", True, raising=False)
    u_on, _p_on, _h_on = await _seed_partner(
        db_session,
        client,
        email="a15-on@example.com",
        phone="01700000002",
        available_balance=1000,
    )
    u_on_id = u_on.id
    order_on = Order(
        number=f"IM-A15N{uuid.uuid4().hex[:4].upper()}",
        source="direct",
        delivery_zone="inside_dhaka",
        status=OrderStatus.DELIVERED.value,
        dropshipper_id=u_on_id,
        dropship_profit_amount=300,
        customer_name="Buyer",
        phone="01700000092",
        district="Dhaka",
        area="Dhanmondi",
        address="House 1",
        subtotal=1300,
        shipping=60,
        total=1360,
        delivered_at=datetime.now(UTC) - timedelta(days=5),
    )
    db_session.add(order_on)
    await db_session.flush()
    await dropship_wallet_service.on_dropship_order_delivered(db_session, order_on)
    await dropship_wallet_service.settle_matured_pending_profits(db_session, u_on_id)
    await db_session.commit()

    await dropship_wallet_service.on_dropship_order_returned(db_session, order_on)
    # Replaying return hook must NOT double-debit
    await dropship_wallet_service.on_dropship_order_returned(db_session, order_on)
    await db_session.commit()

    p_on = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == u_on_id)
    )
    assert p_on is not None
    # 1000 initial + 300 unlocked - 60 RTO - 300 clawback = 940
    assert p_on.available_balance == 940
    clawback_count = int(
        await db_session.scalar(
            select(func.count(DropshipperWalletTransaction.id)).where(
                DropshipperWalletTransaction.dropshipper_id == u_on_id,
                DropshipperWalletTransaction.entry_type == "profit_clawback",
            )
        )
        or 0
    )
    assert clawback_count == 1


@pytest.mark.asyncio
async def test_payout_idempotency_key_creates_single_payout(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    from app.models.dropshipping import DropshipperPayoutRequest

    user, _profile, headers = await _seed_partner(
        db_session, client, email="payout-idem@example.com", available_balance=2000
    )
    user_id = user.id
    idem_key = f"payout-{uuid.uuid4().hex}"

    r1 = await client.post(
        "/api/v1/dropshipper/payouts",
        headers={**headers, "Idempotency-Key": idem_key},
        json={
            "amount": 600,
            "payout_method": "bkash",
            "payout_account_number": "01700000001",
            "payout_account_name": "QA Partner",
        },
    )
    assert r1.status_code == 201, r1.text

    r2 = await client.post(
        "/api/v1/dropshipper/payouts",
        headers={**headers, "Idempotency-Key": idem_key},
        json={
            "amount": 600,
            "payout_method": "bkash",
            "payout_account_number": "01700000001",
            "payout_account_name": "QA Partner",
        },
    )
    assert r2.status_code == 201, r2.text
    assert r2.json()["id"] == r1.json()["id"]

    count = int(
        await db_session.scalar(
            select(func.count(DropshipperPayoutRequest.id)).where(
                DropshipperPayoutRequest.dropshipper_id == user_id
            )
        )
        or 0
    )
    assert count == 1
    profile = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user_id)
    )
    assert profile is not None
    assert profile.available_balance == 1400


@pytest.mark.asyncio
async def test_b01_storefront_checkout_below_minimum_accepted_and_held(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    """Storefront/auto checkout below wholesale+fees must never 422 or leak fees to customers."""
    from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
    from app.models.order import Order, OrderActivity
    from app.models.product import Product

    user, profile, _headers = await _seed_partner(
        db_session, client, email="b01-storefront@example.com", available_balance=1000
    )
    user_id = user.id
    profile.auto_forward_orders = True
    slug = f"b01-store-{uuid.uuid4().hex[:6]}"
    store = DropshipperStore(
        dropshipper_id=user_id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": profile.shop_name, "phone": "01700000001"},
    )
    db_session.add(store)
    await db_session.flush()

    # Wholesale=1000, platform_fee=5% (50) + packaging=20 -> min_selling_price=1070
    prod = Product(
        title="Storefront Mug",
        slug=f"storefront-mug-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    db_session.add(prod)
    await db_session.flush()

    # Partner's storefront listing is priced at 1020 (below 1070 -> profit = -50)
    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=prod.id,
            selling_price=1020,
            is_featured=True,
        )
    )
    await db_session.commit()
    prod_id = str(prod.id)

    res = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"sf-neg-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Store Customer",
            "phone": "01700000088",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 12, Road 5",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert res.status_code == 201, res.text
    raw_text = res.text.lower()
    for forbidden in ("wholesale", "platform_fee", "packaging_fee", "negative_profit", "হোলসেল"):
        assert forbidden not in raw_text

    body = res.json()
    order = await db_session.scalar(select(Order).where(Order.number == body["order_number"]))
    assert order is not None
    assert order.partner_fulfillment_status == "pending_partner"
    assert order.sent_to_implesia_at is None
    assert order.dropship_profit_amount == -50

    activities = (
        await db_session.scalars(select(OrderActivity).where(OrderActivity.order_id == order.id))
    ).all()
    assert any(
        isinstance(a.detail, dict) and a.detail.get("needs_admin_review") is True
        for a in activities
    )


@pytest.mark.asyncio
async def test_b01_profit_thresholds_zero_low_warning_and_negative(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    """Partner flows: profit=0 & profit=10 accepted with low_profit_warning; profit=-1 rejected."""
    from app.models.product import Product

    _user, _profile, headers = await _seed_partner(
        db_session, client, email="b01-thresh@example.com", available_balance=1000
    )
    # Wholesale=1000, platform_fee=5% (50) + packaging=20 -> min=1070
    prod = Product(
        title="Threshold Lamp",
        slug=f"thresh-lamp-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    db_session.add(prod)
    await db_session.commit()
    prod_id = str(prod.id)

    # profit = -1 (selling 1069) -> 422 negative_profit
    q_neg = await client.post(
        "/api/v1/dropshipper/orders/quote",
        headers=headers,
        json={
            "district": "Dhaka",
            "area": "Dhanmondi",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1069}],
        },
    )
    assert q_neg.status_code == 422, q_neg.text
    assert q_neg.json()["error"]["code"] == "negative_profit"

    # profit = 0 (selling 1070) -> 200 accepted + low_profit_warning=True
    q_zero = await client.post(
        "/api/v1/dropshipper/orders/quote",
        headers=headers,
        json={
            "district": "Dhaka",
            "area": "Dhanmondi",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1070}],
        },
    )
    assert q_zero.status_code == 200, q_zero.text
    assert q_zero.json()["profit_amount"] == 0
    assert q_zero.json()["low_profit_warning"] is True
    assert q_zero.json()["low_profit_threshold"] == 20

    # profit = 10 (selling 1080) -> 200 quote + 201 create with low_profit_warning=True
    q_low = await client.post(
        "/api/v1/dropshipper/orders/quote",
        headers=headers,
        json={
            "district": "Dhaka",
            "area": "Dhanmondi",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1080}],
        },
    )
    assert q_low.status_code == 200, q_low.text
    assert q_low.json()["profit_amount"] == 10
    assert q_low.json()["low_profit_warning"] is True
    assert q_low.json()["low_profit_threshold"] == 20

    o_low = await client.post(
        "/api/v1/dropshipper/orders",
        headers={**headers, "Idempotency-Key": f"b01-low-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Low Margin Buyer",
            "phone": "01700000077",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "House 9, Road 3",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1080}],
        },
    )
    assert o_low.status_code == 201, o_low.text
    assert o_low.json()["profit_amount"] == 10
    assert o_low.json()["low_profit_warning"] is True
    assert o_low.json()["low_profit_threshold"] == 20

    # profit = 20 (selling 1090) -> 200 accepted, low_profit_warning=False
    q_ok = await client.post(
        "/api/v1/dropshipper/orders/quote",
        headers=headers,
        json={
            "district": "Dhaka",
            "area": "Dhanmondi",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1090}],
        },
    )
    assert q_ok.status_code == 200, q_ok.text
    assert q_ok.json()["profit_amount"] == 20
    assert q_ok.json()["low_profit_warning"] is False
    assert q_ok.json()["low_profit_threshold"] is None


@pytest.mark.asyncio
async def test_a01_grace_and_expired_renewal_starts_from_now(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    """Renewing a GRACE or EXPIRED subscription starts the new period from now (not past end)."""
    await dropship_subscription_service.ensure_default_plans(db_session)
    growth = await _get_plan(db_session, "growth")
    growth_id = str(growth.id)

    for label, status_val, days_ago, phone in (
        ("grace", SubscriptionStatus.GRACE.value, 2, "01700000051"),
        ("expired", SubscriptionStatus.EXPIRED.value, 10, "01700000052"),
    ):
        user, _profile, headers = await _seed_partner(
            db_session,
            client,
            email=f"a01-{label}@example.com",
            phone=phone,
            available_balance=5000,
        )
        user_id = user.id
        now = datetime.now(UTC)
        past_end = now - timedelta(days=days_ago)
        db_session.add(
            DropshipperSubscription(
                dropshipper_id=user_id,
                plan_id=growth.id,
                billing_cycle="monthly",
                status=status_val,
                auto_renew=True,
                current_period_start=past_end - timedelta(days=30),
                current_period_end=past_end,
                grace_ends_at=past_end + timedelta(days=3),
            )
        )
        await db_session.commit()

        before = datetime.now(UTC)
        res = await client.post(
            "/api/v1/dropshipper/billing/subscribe-wallet",
            headers={**headers, "Idempotency-Key": f"renew-{label}-{uuid.uuid4().hex}"},
            json={"plan_id": growth_id, "billing_cycle": "monthly", "auto_renew": True},
        )
        assert res.status_code == 200, res.text

        sub = await db_session.scalar(
            select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user_id)
        )
        assert sub is not None and sub.current_period_end is not None
        new_end = (
            sub.current_period_end.replace(tzinfo=UTC)
            if sub.current_period_end.tzinfo is None
            else sub.current_period_end
        )
        expected_end = before + timedelta(days=30)
        assert abs((new_end - expected_end).total_seconds()) < 10


@pytest.mark.asyncio
async def test_b01_storefront_held_sends_partner_pending_and_admin_review_notifications(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Held storefront order must NOT send auto-forwarded; sends pending_confirm + admin review."""
    from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
    from app.models.notification import CustomerNotification
    from app.models.product import Product
    from app.services import dropship_notification_service, dropship_routing_service

    user, profile, _headers = await _seed_partner(
        db_session, client, email="b01-notif@example.com", available_balance=1000
    )
    user_id = user.id
    profile.auto_forward_orders = True
    slug = f"b01-notif-{uuid.uuid4().hex[:6]}"
    store = DropshipperStore(
        dropshipper_id=user_id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": profile.shop_name, "phone": "01700000001"},
    )
    db_session.add(store)
    await db_session.flush()

    prod = Product(
        title="Notif Flask",
        slug=f"notif-flask-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    db_session.add(prod)
    await db_session.flush()

    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=prod.id,
            selling_price=1020,
            is_featured=True,
        )
    )
    await db_session.commit()
    prod_id = str(prod.id)

    auto_fwd_calls: list[object] = []
    pending_calls: list[dict[str, object]] = []
    admin_calls: list[dict[str, object]] = []

    orig_auto = dropship_routing_service.notify_partner_auto_forwarded
    orig_pending = dropship_routing_service.notify_partner_pending_confirm
    orig_admin = dropship_notification_service.notify_admin_dropship_event

    async def _spy_auto(*args: object, **kwargs: object) -> None:
        auto_fwd_calls.append(kwargs)
        await orig_auto(*args, **kwargs)  # type: ignore[arg-type]

    async def _spy_pending(*args: object, **kwargs: object) -> None:
        pending_calls.append(dict(kwargs))
        await orig_pending(*args, **kwargs)  # type: ignore[arg-type]

    async def _spy_admin(*args: object, **kwargs: object) -> None:
        admin_calls.append(dict(kwargs))
        await orig_admin(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(dropship_routing_service, "notify_partner_auto_forwarded", _spy_auto)
    monkeypatch.setattr(dropship_routing_service, "notify_partner_pending_confirm", _spy_pending)
    monkeypatch.setattr(dropship_notification_service, "notify_admin_dropship_event", _spy_admin)

    res = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"sf-notif-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Notif Buyer",
            "phone": "01700000081",
            "district": "Dhaka",
            "area": "Uttara",
            "address": "Sector 7, Road 10",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert res.status_code == 201, res.text
    for forbidden in ("wholesale", "platform_fee", "packaging_fee", "negative_profit", "হোলসেল"):
        assert forbidden not in res.text.lower()

    assert len(auto_fwd_calls) == 0
    assert len(pending_calls) == 1
    gf = pending_calls[0].get("guard_failure")
    assert gf is not None
    assert getattr(gf, "code", None) == "pricing_review_required"

    assert len(admin_calls) == 1
    assert "needs review" in str(admin_calls[0].get("title", "")).lower()
    assert "needs review" in str(admin_calls[0].get("body", "")).lower()

    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == user_id)
        )
    ).all()
    assert any(
        n.type == "dropshipper_order_action"
        and ("held" in n.title.lower() or "আটকে আছে" in n.title)
        for n in notifs
    )
    assert not any("auto-forwarded" in n.title.lower() or "স্বয়ংক্রিয়ভাবে" in n.title for n in notifs)


@pytest.mark.asyncio
async def test_b01_storefront_below_min_sell_price_with_positive_profit_held(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    """Below product.min_sell_price with profit >= 0: partner gets 422; storefront 201 + held."""
    from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
    from app.models.order import Order, OrderActivity
    from app.models.product import Product

    user, profile, headers = await _seed_partner(
        db_session, client, email="b01-minsell@example.com", available_balance=1000
    )
    user_id = user.id
    profile.auto_forward_orders = True
    slug = f"b01-minsell-{uuid.uuid4().hex[:6]}"
    store = DropshipperStore(
        dropshipper_id=user_id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": profile.shop_name, "phone": "01700000001"},
    )
    db_session.add(store)
    await db_session.flush()

    # Wholesale=1000, fees=50+20=70, min_sell_price=1300.
    # Selling at 1200 gives profit=+130 (>= 0) but violates min_sell_price (1300).
    prod = Product(
        title="MinSell Watch",
        slug=f"minsell-watch-{uuid.uuid4().hex[:6]}",
        price=1800,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        min_sell_price=1300,
        content={},
    )
    db_session.add(prod)
    await db_session.flush()

    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=prod.id,
            selling_price=1200,
            is_featured=True,
        )
    )
    await db_session.commit()
    prod_id = str(prod.id)

    # Partner flow still rejects 1200 (< min_sell_price 1300) with 422
    q_partner = await client.post(
        "/api/v1/dropshipper/orders/quote",
        headers=headers,
        json={
            "district": "Dhaka",
            "area": "Banani",
            "items": [{"product_id": prod_id, "quantity": 1, "selling_price": 1200}],
        },
    )
    assert q_partner.status_code == 422, q_partner.text

    # Storefront checkout accepts with 201 and holds as pending_partner (never auto-forwards)
    res = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"sf-minsell-{uuid.uuid4().hex}"},
        json={
            "customer_name": "MinSell Buyer",
            "phone": "01700000082",
            "district": "Dhaka",
            "area": "Banani",
            "address": "House 5, Road 11",
            "items": [{"product_id": prod_id, "quantity": 1}],
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    order = await db_session.scalar(select(Order).where(Order.number == body["order_number"]))
    assert order is not None
    assert order.dropship_profit_amount == 130
    assert order.partner_fulfillment_status == "pending_partner"
    assert order.sent_to_implesia_at is None

    activities = (
        await db_session.scalars(select(OrderActivity).where(OrderActivity.order_id == order.id))
    ).all()
    assert any(
        isinstance(a.detail, dict)
        and a.detail.get("needs_admin_review") is True
        and "below_min_sell_price" in (a.detail.get("reasons") or [])
        for a in activities
    )


@pytest.mark.asyncio
async def test_b01_partner_forward_blocked_while_held_single_bulk_and_allowed_after_admin_approve(
    db_session: AsyncSession, client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    """Held storefront order cannot be forwarded by partner until admin approves."""
    from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
    from app.models.order import ActivityAction, Order, OrderActivity
    from app.models.product import Product
    from app.services import order_service

    user, profile, headers = await _seed_partner(
        db_session, client, email="b01-gate@example.com", available_balance=1000
    )
    user_id = user.id
    # Disable auto-forward so both orders start as pending_partner (one held, one normal)
    profile.auto_forward_orders = False
    slug = f"b01-gate-{uuid.uuid4().hex[:6]}"
    store = DropshipperStore(
        dropshipper_id=user_id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": profile.shop_name, "phone": "01700000001"},
    )
    db_session.add(store)
    await db_session.flush()

    # Held product: wholesale=1000, fees=70 -> storefront price=1020 -> negative profit (-50)
    prod_held = Product(
        title="Held Gadget",
        slug=f"held-gadget-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    # Normal product: wholesale=1000, fees=70 -> storefront price=1250 -> profit=+180
    prod_ok = Product(
        title="Normal Gadget",
        slug=f"normal-gadget-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    db_session.add_all([prod_held, prod_ok])
    await db_session.flush()

    db_session.add_all(
        [
            DropshipperStoreProduct(
                store_id=store.id,
                product_id=prod_held.id,
                selling_price=1020,
                is_featured=True,
            ),
            DropshipperStoreProduct(
                store_id=store.id,
                product_id=prod_ok.id,
                selling_price=1250,
                is_featured=False,
            ),
        ]
    )
    await db_session.commit()
    prod_held_id = str(prod_held.id)
    prod_ok_id = str(prod_ok.id)

    r_held = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"gate-held-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Held Buyer",
            "phone": "01700000083",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "House 10, Road 4",
            "items": [{"product_id": prod_held_id, "quantity": 1}],
        },
    )
    assert r_held.status_code == 201, r_held.text
    held_num = r_held.json()["order_number"]

    r_ok = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"gate-ok-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Normal Buyer",
            "phone": "01700000084",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "House 11, Road 4",
            "items": [{"product_id": prod_ok_id, "quantity": 1}],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    ok_num = r_ok.json()["order_number"]

    # Partner order list reflects needs_admin_review accurately
    list_res = await client.get("/api/v1/dropshipper/orders", headers=headers)
    assert list_res.status_code == 200, list_res.text
    by_num = {it["number"]: it for it in list_res.json()["items"]}
    assert by_num[held_num]["needs_admin_review"] is True
    assert by_num[ok_num]["needs_admin_review"] is False

    # 1. Single partner Confirm & Send on held order -> 409 admin_review_pending
    s1 = await client.post(
        f"/api/v1/dropshipper/orders/{held_num}/send-to-implesia",
        headers=headers,
    )
    assert s1.status_code == 409, s1.text
    assert s1.json()["error"]["code"] == "admin_review_pending"

    # Unrelated note_changed activity must NOT clear the admin review hold
    held_order = await db_session.scalar(select(Order).where(Order.number == held_num))
    assert held_order is not None
    held_order_id = held_order.id
    order_service.log_activity(
        db_session,
        held_order_id,
        None,
        ActivityAction.NOTE_CHANGED.value,
        "Customer asked to call before delivery",
        {"note": "Call before delivery"},
    )
    await db_session.commit()

    s2 = await client.post(
        f"/api/v1/dropshipper/orders/{held_num}/send-to-implesia",
        headers=headers,
    )
    assert s2.status_code == 409, s2.text
    assert s2.json()["error"]["code"] == "admin_review_pending"

    # 2. Bulk confirm skips held order and reports it while confirming the normal order
    bulk_res = await client.post(
        "/api/v1/dropshipper/orders/bulk-confirm",
        headers=headers,
        json={"order_numbers": [held_num, ok_num]},
    )
    assert bulk_res.status_code == 200, bulk_res.text
    bulk_body = bulk_res.json()
    assert bulk_body["confirmed"] == [ok_num]
    assert len(bulk_body["failed"]) == 1
    assert bulk_body["failed"][0]["order_number"] == held_num
    assert "admin" in bulk_body["failed"][0]["reason"].lower()

    # 3. Admin approves pricing review (idempotent on repeat call)
    a1 = await client.post(
        f"/api/v1/admin/orders/{held_order_id}/approve-pricing-review",
        headers=auth_headers,
    )
    assert a1.status_code == 200, a1.text

    a2 = await client.post(
        f"/api/v1/admin/orders/{held_order_id}/approve-pricing-review",
        headers=auth_headers,
    )
    assert a2.status_code == 200, a2.text

    approvals = [
        act
        for act in (
            await db_session.scalars(
                select(OrderActivity).where(OrderActivity.order_id == held_order_id)
            )
        ).all()
        if isinstance(act.detail, dict) and act.detail.get("admin_review_approved") is True
    ]
    assert len(approvals) == 1

    # 4. Partner can now forward the previously held order
    s3 = await client.post(
        f"/api/v1/dropshipper/orders/{held_num}/send-to-implesia",
        headers=headers,
    )
    assert s3.status_code == 200, s3.text
    assert s3.json()["partner_fulfillment_status"] == "sent_to_implesia"
    assert s3.json()["needs_admin_review"] is False


@pytest.mark.asyncio
async def test_b01_admin_order_list_detail_needs_review_and_approve_guards(
    db_session: AsyncSession, client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    """Admin order list & detail expose needs_admin_review; approve rejects non-held with 422."""
    from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
    from app.models.order import Order
    from app.models.product import Product

    user, profile, headers = await _seed_partner(
        db_session, client, email="b01-r5-admin@example.com", available_balance=1000
    )
    user_id = user.id
    profile.auto_forward_orders = False
    slug = f"b01-r5-{uuid.uuid4().hex[:6]}"
    store = DropshipperStore(
        dropshipper_id=user_id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": profile.shop_name, "phone": "01700000001"},
    )
    db_session.add(store)
    await db_session.flush()

    p_held = Product(
        title="R5 Held Item",
        slug=f"r5-held-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    p_ok = Product(
        title="R5 Normal Item",
        slug=f"r5-ok-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    db_session.add_all([p_held, p_ok])
    await db_session.flush()
    db_session.add_all(
        [
            DropshipperStoreProduct(
                store_id=store.id, product_id=p_held.id, selling_price=1020, is_featured=True
            ),
            DropshipperStoreProduct(
                store_id=store.id, product_id=p_ok.id, selling_price=1250, is_featured=False
            ),
        ]
    )
    await db_session.commit()
    p_held_id, p_ok_id = str(p_held.id), str(p_ok.id)

    r_held = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"r5-held-{uuid.uuid4().hex}"},
        json={
            "customer_name": "R5 Held Buyer",
            "phone": "01700000085",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "House 1, Road 1",
            "items": [{"product_id": p_held_id, "quantity": 1}],
        },
    )
    assert r_held.status_code == 201, r_held.text
    held_num = r_held.json()["order_number"]

    r_ok = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"r5-ok-{uuid.uuid4().hex}"},
        json={
            "customer_name": "R5 Normal Buyer",
            "phone": "01700000086",
            "district": "Dhaka",
            "area": "Dhanmondi",
            "address": "House 2, Road 1",
            "items": [{"product_id": p_ok_id, "quantity": 1}],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    ok_num = r_ok.json()["order_number"]

    held_order = await db_session.scalar(select(Order).where(Order.number == held_num))
    ok_order = await db_session.scalar(select(Order).where(Order.number == ok_num))
    assert held_order is not None and ok_order is not None
    held_id, ok_id = held_order.id, ok_order.id

    # Admin list & detail expose needs_admin_review
    admin_list = await client.get("/api/v1/admin/orders?scope=all", headers=auth_headers)
    assert admin_list.status_code == 200, admin_list.text
    by_num = {it["number"]: it for it in admin_list.json()["items"]}
    assert by_num[held_num]["needs_admin_review"] is True
    assert by_num[ok_num]["needs_admin_review"] is False

    admin_detail = await client.get(f"/api/v1/admin/orders/{held_id}", headers=auth_headers)
    assert admin_detail.status_code == 200, admin_detail.text
    assert admin_detail.json()["needs_admin_review"] is True

    # Approving a non-held order returns 422 order_not_held_for_review
    bad_approve = await client.post(
        f"/api/v1/admin/orders/{ok_id}/approve-pricing-review",
        headers=auth_headers,
    )
    assert bad_approve.status_code == 422, bad_approve.text
    assert bad_approve.json()["error"]["code"] == "order_not_held_for_review"

    # Approving the held order clears needs_admin_review and is idempotent on repeat
    ok_approve = await client.post(
        f"/api/v1/admin/orders/{held_id}/approve-pricing-review",
        headers=auth_headers,
    )
    assert ok_approve.status_code == 200, ok_approve.text
    assert ok_approve.json()["needs_admin_review"] is False

    repeat_approve = await client.post(
        f"/api/v1/admin/orders/{held_id}/approve-pricing-review",
        headers=auth_headers,
    )
    assert repeat_approve.status_code == 200, repeat_approve.text
    assert repeat_approve.json()["needs_admin_review"] is False

    # Partner send_order_to_implesia (first call & replay) returns needs_admin_review=False
    s1 = await client.post(
        f"/api/v1/dropshipper/orders/{held_num}/send-to-implesia",
        headers=headers,
    )
    assert s1.status_code == 200, s1.text
    assert s1.json()["needs_admin_review"] is False

    s2 = await client.post(
        f"/api/v1/dropshipper/orders/{held_num}/send-to-implesia",
        headers=headers,
    )
    assert s2.status_code == 200, s2.text
    assert s2.json()["needs_admin_review"] is False


@pytest.mark.asyncio
async def test_b01_held_order_never_autocancelled_and_sends_single_24h_admin_reminder(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pending_partner expiry job skips held orders from auto-cancel and sends 1 admin reminder."""
    from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
    from app.models.order import Order, OrderStatus
    from app.models.product import Product
    from app.services import dropship_expiry_service, dropship_notification_service

    user, profile, _headers = await _seed_partner(
        db_session, client, email="b01-r5-exp@example.com", available_balance=1000
    )
    user_id = user.id
    profile.auto_forward_orders = False
    slug = f"b01-exp-{uuid.uuid4().hex[:6]}"
    store = DropshipperStore(
        dropshipper_id=user_id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": profile.shop_name, "phone": "01700000001"},
    )
    db_session.add(store)
    await db_session.flush()

    p_held = Product(
        title="Exp Held Item",
        slug=f"exp-held-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    p_ok = Product(
        title="Exp Normal Item",
        slug=f"exp-ok-{uuid.uuid4().hex[:6]}",
        price=1500,
        quantity=10,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        content={},
    )
    db_session.add_all([p_held, p_ok])
    await db_session.flush()
    db_session.add_all(
        [
            DropshipperStoreProduct(
                store_id=store.id, product_id=p_held.id, selling_price=1020, is_featured=True
            ),
            DropshipperStoreProduct(
                store_id=store.id, product_id=p_ok.id, selling_price=1250, is_featured=False
            ),
        ]
    )
    await db_session.commit()
    p_held_id, p_ok_id = str(p_held.id), str(p_ok.id)

    r_held = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"exp-held-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Exp Held Buyer",
            "phone": "01700000087",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 3, Road 2",
            "items": [{"product_id": p_held_id, "quantity": 1}],
        },
    )
    assert r_held.status_code == 201, r_held.text
    held_num = r_held.json()["order_number"]

    r_ok = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": f"exp-ok-{uuid.uuid4().hex}"},
        json={
            "customer_name": "Exp Normal Buyer",
            "phone": "01700000088",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 4, Road 2",
            "items": [{"product_id": p_ok_id, "quantity": 1}],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    ok_num = r_ok.json()["order_number"]

    admin_reminders: list[dict[str, object]] = []
    orig_notify = dropship_notification_service.notify_admin_dropship_event

    async def _spy_admin(*args: object, **kwargs: object) -> None:
        if kwargs.get("event_type") == "storefront_pricing_review_reminder":
            admin_reminders.append(dict(kwargs))
        await orig_notify(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(dropship_notification_service, "notify_admin_dropship_event", _spy_admin)

    # Simulate 50 hours later (past 48h auto-cancel threshold)
    future_now = datetime.now(UTC) + timedelta(hours=50)
    res1 = await dropship_expiry_service.run_pending_partner_orders_job(db_session, now=future_now)
    assert res1["auto_cancelled"] == 1
    assert res1["admin_reminded_24h"] == 1
    assert len(admin_reminders) == 1

    held_after = await db_session.scalar(select(Order).where(Order.number == held_num))
    ok_after = await db_session.scalar(select(Order).where(Order.number == ok_num))
    assert held_after is not None and ok_after is not None
    assert held_after.status == OrderStatus.NEW.value
    assert held_after.partner_fulfillment_status == "pending_partner"
    assert ok_after.status == OrderStatus.CANCELLED.value

    # Re-running 2 hours later (same day / < 24h) must NOT cancel or send duplicate reminder
    res2 = await dropship_expiry_service.run_pending_partner_orders_job(
        db_session, now=future_now + timedelta(hours=2)
    )
    assert res2["auto_cancelled"] == 0
    assert res2["admin_reminded_24h"] == 0
    assert len(admin_reminders) == 1

    # Re-running 25 hours later (next day / >= 24h) sends reminder #2 while still held
    res3 = await dropship_expiry_service.run_pending_partner_orders_job(
        db_session, now=future_now + timedelta(hours=25)
    )
    assert res3["auto_cancelled"] == 0
    assert res3["admin_reminded_24h"] == 1
    assert len(admin_reminders) == 2


@pytest.mark.asyncio
async def test_b01_held_state_deterministic_on_identical_timestamps(
    db_session: AsyncSession, client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    """Hold/approval check must be order-independent even when timestamps tie."""
    from app.models.order import ActivityAction, Order, OrderActivity, OrderStatus
    from app.services import dropship_routing_service

    user, _profile, headers = await _seed_partner(
        db_session, client, email="b01-tie@example.com", available_balance=1000
    )
    user_id = user.id
    same_ts = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
    order = Order(
        number=f"IM-TIE{uuid.uuid4().hex[:5].upper()}",
        source="direct",
        delivery_zone="inside",
        status=OrderStatus.NEW.value,
        dropshipper_id=user_id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="pending_partner",
        dropship_profit_amount=-50,
        customer_name="Tie Buyer",
        phone="01700000089",
        district="Dhaka",
        area="Dhanmondi",
        address="House 9, Road 1",
        subtotal=1020,
        shipping=60,
        total=1080,
        inventory_held=True,
    )
    db_session.add(order)
    await db_session.flush()
    order_id = order.id
    order_number = order.number

    # Force approval UUID < hold UUID with IDENTICAL created_at timestamp
    low_uuid = uuid.UUID("00000000-0000-0000-0000-000000000001")
    high_uuid = uuid.UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    db_session.add_all(
        [
            OrderActivity(
                id=low_uuid,
                order_id=order_id,
                actor_user_id=None,
                action=ActivityAction.NOTE_CHANGED.value,
                summary="Admin approved pricing review hold",
                detail={"admin_review_approved": True, "needs_admin_review": False},
                created_at=same_ts,
            ),
            OrderActivity(
                id=high_uuid,
                order_id=order_id,
                actor_user_id=None,
                action=ActivityAction.NOTE_CHANGED.value,
                summary="Storefront order held for pricing review",
                detail={"needs_admin_review": True, "reason": "negative_profit"},
                created_at=same_ts,
            ),
        ]
    )
    await db_session.commit()

    # Must deterministically report NOT held (approval exists)
    assert (
        await dropship_routing_service.is_order_held_for_admin_review(db_session, order_id) is False
    )

    # Repeat approve must be idempotent (no 2nd approval row written)
    rep = await client.post(
        f"/api/v1/admin/orders/{order_id}/approve-pricing-review",
        headers=auth_headers,
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["needs_admin_review"] is False
    approvals = [
        a
        for a in (
            await db_session.scalars(
                select(OrderActivity).where(OrderActivity.order_id == order_id)
            )
        ).all()
        if isinstance(a.detail, dict) and a.detail.get("admin_review_approved") is True
    ]
    assert len(approvals) == 1

    # Partner forward must succeed cleanly
    fwd = await client.post(
        f"/api/v1/dropshipper/orders/{order_number}/send-to-implesia",
        headers=headers,
    )
    assert fwd.status_code == 200, fwd.text
    assert fwd.json()["partner_fulfillment_status"] == "sent_to_implesia"
