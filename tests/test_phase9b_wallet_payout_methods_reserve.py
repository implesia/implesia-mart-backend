"""Phase 9B tests: multi-payout methods, Hybrid RTO reserve, admin topups & partner wallet."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnprocessableError
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import DropshipperPlan, DropshipperPlanPaymentRequest
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshippingSettings,
    PayoutMethod,
)
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.schemas.dropshipping import (
    DropshipperPayoutCreateRequest,
    DropshipperPayoutMethodCreate,
    DropshipperTopupCreateRequest,
)
from app.services import admin_dropshipper_console_service, dropship_wallet_service


async def _seed_partner(
    db: AsyncSession,
    *,
    available_balance: int = 2000,
    shop_slug: str = "phase9b-shop",
) -> tuple[User, DropshipperProfile]:
    settings = await db.get(DropshippingSettings, 1)
    if settings is None:
        settings = DropshippingSettings(
            id=1,
            enabled=True,
            min_withdrawal_amount=500,
            dropship_rto_reserve_amount=500,
            payout_account_change_cooldown_hours=0,
        )
        db.add(settings)
    else:
        settings.enabled = True
        settings.min_withdrawal_amount = 500
        settings.dropship_rto_reserve_amount = 500
        settings.payout_account_change_cooldown_hours = 0

    user = User(
        id=uuid.uuid4(),
        email=f"p9b-{uuid.uuid4().hex[:8]}@example.com",
        phone=f"017{uuid.uuid4().int % 100000000:08d}",
        full_name="Phase 9B Partner",
        password_hash="not-a-real-hash",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        id=uuid.uuid4(),
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=shop_slug,
        shop_name="Phase 9B Shop",
        shop_phone="01711112222",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01711112222",
        payout_account_name="Partner Personal",
        available_balance=available_balance,
    )
    db.add(profile)
    await db.commit()
    return user, profile


@pytest.mark.asyncio
async def test_saved_payout_methods_crud_and_bank_withdrawal(db_session: AsyncSession) -> None:
    user, profile = await _seed_partner(db_session, available_balance=2000, shop_slug="p9b-crud")

    # 1. Listing seeds legacy verified profile method automatically
    initial = await dropship_wallet_service.list_my_payout_methods(db_session, user)
    assert initial.total == 1
    assert initial.items[0].method == PayoutMethod.BKASH
    assert initial.items[0].is_default is True

    # 2. Add a Bank payout method with branch + routing number
    bank = await dropship_wallet_service.create_my_payout_method(
        db_session,
        user,
        DropshipperPayoutMethodCreate(
            method=PayoutMethod.BANK,
            account_name="Phase 9B Enterprise",
            account_number="20501234567890",
            bank_name="Dutch-Bangla Bank",
            branch_name="Banani Branch",
            routing_number="090260434",
            is_default=True,
        ),
    )
    assert bank.method == PayoutMethod.BANK
    assert bank.bank_name == "Dutch-Bangla Bank"
    assert bank.branch_name == "Banani Branch"
    assert bank.routing_number == "090260434"
    assert bank.is_default is True

    # Default synced back to legacy profile columns for backward compatibility
    await db_session.refresh(profile)
    assert profile.payout_method == PayoutMethod.BANK.value
    assert profile.payout_account_number == "20501234567890"
    assert profile.bank_name == "Dutch-Bangla Bank"

    # 3. Withdraw directly to the saved Bank payout method (with idempotency key)
    payout = await dropship_wallet_service.create_payout_request(
        db_session,
        user,
        DropshipperPayoutCreateRequest(amount=1000, payout_method_id=bank.id),
        idempotency_key="p9b-bank-wd-1",
    )
    assert payout.payout_method == PayoutMethod.BANK
    assert payout.payout_method_id == bank.id
    assert payout.bank_name == "Dutch-Bangla Bank"
    assert payout.routing_number == "090260434"

    # Replay with same idempotency key returns identical payout without double debit
    replayed = await dropship_wallet_service.create_payout_request(
        db_session,
        user,
        DropshipperPayoutCreateRequest(amount=1000, payout_method_id=bank.id),
        idempotency_key="p9b-bank-wd-1",
    )
    assert replayed.id == payout.id
    await db_session.refresh(profile)
    assert profile.available_balance == 1000


@pytest.mark.asyncio
async def test_hybrid_rto_safety_reserve_rule(db_session: AsyncSession) -> None:
    user, profile = await _seed_partner(db_session, available_balance=1200, shop_slug="p9b-rto")

    # 0 in-transit orders -> reserve is 0, full 1200 is withdrawable
    summary_idle = await dropship_wallet_service.get_wallet_summary(db_session, user)
    assert summary_idle.in_transit_orders_count == 0
    assert summary_idle.rto_reserve_amount == 0
    assert summary_idle.withdrawable_balance == 1200

    # Add 1 active/in-transit (shipped) order -> 500 reserve held, withdrawable = 700
    order = Order(
        id=uuid.uuid4(),
        number=f"IMP-P9B-{uuid.uuid4().hex[:6].upper()}",
        source="direct",
        dropshipper_id=user.id,
        status=OrderStatus.SHIPPED.value,
        customer_name="Test Buyer",
        phone="01700000001",
        address="Dhaka",
        district="Dhaka",
        area="Dhanmondi",
        delivery_zone="inside",
        subtotal=1200,
        shipping=60,
        total=1260,
    )
    db_session.add(order)
    await db_session.commit()

    summary_active = await dropship_wallet_service.get_wallet_summary(db_session, user)
    assert summary_active.in_transit_orders_count == 1
    assert summary_active.rto_reserve_amount == 500
    assert summary_active.withdrawable_balance == 700

    # Attempting to withdraw 900 (> 700 withdrawable) fails with rto_reserve_required
    with pytest.raises(UnprocessableError) as exc_info:
        await dropship_wallet_service.create_payout_request(
            db_session,
            user,
            DropshipperPayoutCreateRequest(amount=900),
            idempotency_key="p9b-rto-fail",
        )
    assert exc_info.value.code == "rto_reserve_required"

    # Withdrawing 700 (<= withdrawable) succeeds
    ok_payout = await dropship_wallet_service.create_payout_request(
        db_session,
        user,
        DropshipperPayoutCreateRequest(amount=700),
        idempotency_key="p9b-rto-ok",
    )
    assert ok_payout.amount == 700

    # Trusted seller override = 0 waives reserve even with in-transit order
    profile.rto_reserve_override = 0
    await db_session.commit()
    summary_override = await dropship_wallet_service.get_wallet_summary(db_session, user)
    assert summary_override.rto_reserve_amount == 0
    assert summary_override.withdrawable_balance == 500


@pytest.mark.asyncio
async def test_admin_topups_and_partner_wallet_tab_include_full_histories(
    db_session: AsyncSession,
) -> None:
    user, profile = await _seed_partner(db_session, available_balance=1500, shop_slug="p9b-admin")

    store = DropshipperStore(
        id=uuid.uuid4(),
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug="p9b-live-store",
        is_published=True,
    )
    db_session.add(store)

    plan = DropshipperPlan(
        id=uuid.uuid4(),
        slug=f"growth-{uuid.uuid4().hex[:6]}",
        name="Growth",
        monthly_price=990,
        yearly_price=9900,
    )
    db_session.add(plan)
    await db_session.flush()

    plan_pay = DropshipperPlanPaymentRequest(
        id=uuid.uuid4(),
        dropshipper_id=user.id,
        plan_id=plan.id,
        billing_cycle="monthly",
        amount=990,
        payment_method="bkash",
        sender_number="01711112222",
        transaction_id="PLANTRX9B",
        status="pending",
    )
    db_session.add(plan_pay)
    await db_session.commit()

    await dropship_wallet_service.create_topup_request(
        db_session,
        user,
        DropshipperTopupCreateRequest(
            amount=600,
            payment_method="bkash",
            sender_number="01711112222",
            transaction_id="TOPUPTRX9B",
        ),
        idempotency_key="p9b-topup-1",
    )

    admin_topups = await dropship_wallet_service.admin_list_topups(db_session, status="pending")
    matched = [row for row in admin_topups.items if row.transaction_id == "TOPUPTRX9B"]
    assert len(matched) == 1
    assert matched[0].profile_id == profile.id
    assert matched[0].store_slug == "p9b-live-store"
    assert matched[0].shop_name == "Phase 9B Shop"
    assert matched[0].shop_phone == "01711112222"

    wallet_tab = await admin_dropshipper_console_service.get_partner_wallet_tab(
        db_session, profile.id
    )
    assert len(wallet_tab.topups) == 1
    assert wallet_tab.topups[0].transaction_id == "TOPUPTRX9B"
    assert len(wallet_tab.subscription_payments) == 1
    assert wallet_tab.subscription_payments[0].transaction_id == "PLANTRX9B"
    assert wallet_tab.subscription_payments[0].plan_name == "Growth"
    assert wallet_tab.withdrawable_balance == 1500
