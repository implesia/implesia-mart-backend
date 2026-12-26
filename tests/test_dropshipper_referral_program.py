"""Tests for 1-Level Direct Dropshipper Referral Program.

Covers:
1. Delivery milestone auto-credit (5th settled delivery -> +250 referrer, +100 referee)
   with updated running_balance, entry_type='referral_bonus', notifications, and strict idempotency.
2. First paid plan upgrade auto-credit (monthly 20%, yearly 10%) and zero double-credit on renewal.
3. Anti-fraud blocks (shared NID, shared phone, shared payout account) -> status='blocked_fraud',
   amount_bdt=0, zero wallet credit, visible in admin audit endpoint.
4. Dynamic admin settings overrides (referral_enabled=False, custom threshold/amounts/%).
5. Apply flow with valid referral code vs invalid/self code (ignored gracefully without blocking
   signup) + auto-generated referral_code on approval + public referral-code/check endpoint.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperReferralReward,
    DropshipperStatus,
    DropshipperTier,
    DropshipperWalletTransaction,
    DropshippingSettings,
    PayoutMethod,
    ReferralRewardStatus,
    WalletBucket,
    WalletEntryType,
)
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.services import dropship_referral_service, dropship_wallet_service


async def _make_partner(
    client: AsyncClient,
    db: AsyncSession,
    *,
    email: str,
    phone: str,
    shop_slug: str,
    nid: str,
    payout_account: str,
    referral_code: str | None = None,
    referred_by_id: uuid.UUID | None = None,
    available_balance: int = 0,
    pending_balance: int = 0,
) -> tuple[User, DropshipperProfile, dict[str, str]]:
    user = User(
        email=email,
        phone=phone,
        full_name=f"Partner {shop_slug}",
        password_hash=hash_password("RefPass123!"),
        role=UserRole.DROPSHIPPER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    prof = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_slug=shop_slug,
        shop_name=f"Shop {shop_slug}",
        shop_phone=phone,
        contact_email=email,
        nid_number=nid,
        nid_number_normalized=nid,
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number=payout_account,
        referral_code=referral_code,
        referred_by_id=referred_by_id,
        available_balance=available_balance,
        pending_balance=pending_balance,
    )
    db.add(prof)
    await db.commit()
    await db.refresh(user)
    await db.refresh(prof)

    login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": "RefPass123!"},
    )
    assert login.status_code == 200, login.text
    return user, prof, {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _seed_delivered_orders_with_pending_profit(
    db: AsyncSession,
    referee_id: uuid.UUID,
    count: int,
    *,
    matured: bool = True,
) -> None:
    now = datetime.now(UTC)
    unlock_at = now - timedelta(hours=1) if matured else now + timedelta(days=3)
    prof = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == referee_id)
    )
    assert prof is not None
    for idx in range(count):
        order = Order(
            number=f"IMP-REF-{uuid.uuid4().hex[:8].upper()}",
            user_id=None,
            source="direct",
            dropshipper_id=referee_id,
            customer_name=f"Buyer {idx}",
            phone=f"0180000{idx:04d}",
            district="Dhaka",
            area="Mirpur",
            address="Dhaka",
            delivery_zone="inside_dhaka",
            subtotal=500,
            shipping=60,
            total=560,
            status=OrderStatus.DELIVERED.value,
        )
        db.add(order)
        await db.flush()
        tx = DropshipperWalletTransaction(
            dropshipper_id=referee_id,
            order_id=order.id,
            entry_type=WalletEntryType.CREDIT_PENDING.value,
            amount=100,
            balance_bucket=WalletBucket.PENDING.value,
            unlock_at=unlock_at,
            idempotency_key=f"test-pending:{order.id}",
            note="Delivered order profit",
        )
        db.add(tx)
        prof.pending_balance += 100
    await db.commit()


@pytest.mark.asyncio
async def test_delivery_milestone_auto_credit_and_idempotency(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    referrer_user, referrer_prof, referrer_headers = await _make_partner(
        client,
        db_session,
        email="ref-a@example.com",
        phone="01730000101",
        shop_slug="ref-shop-a",
        nid="1000000001",
        payout_account="01730000101",
        referral_code="IMP-ALPHA1",
    )
    referee_user, referee_prof, _ = await _make_partner(
        client,
        db_session,
        email="ref-b@example.com",
        phone="01730000102",
        shop_slug="ref-shop-b",
        nid="1000000002",
        payout_account="01730000102",
        referred_by_id=referrer_user.id,
    )

    # Seed 4 delivered orders -> below default threshold 5, no bonus yet
    await _seed_delivered_orders_with_pending_profit(db_session, referee_user.id, 4, matured=True)
    unlocked = await dropship_wallet_service.settle_matured_pending_profits(
        db_session, referee_user.id
    )
    await db_session.commit()
    assert unlocked == 400

    await db_session.refresh(referrer_prof)
    await db_session.refresh(referee_prof)
    assert referrer_prof.available_balance == 0
    assert referee_prof.available_balance == 400

    # 5th settled delivery triggers milestone auto-credit (+250 referrer, +100 referee)
    await _seed_delivered_orders_with_pending_profit(db_session, referee_user.id, 1, matured=True)
    unlocked2 = await dropship_wallet_service.settle_matured_pending_profits(
        db_session, referee_user.id
    )
    await db_session.commit()
    assert unlocked2 == 100

    await db_session.refresh(referrer_prof)
    await db_session.refresh(referee_prof)
    assert referrer_prof.available_balance == 250
    assert referrer_prof.total_earned == 250
    assert referee_prof.available_balance == 600  # 500 profit + 100 bonus
    assert referee_prof.total_earned == 100

    # Verify ledger entries & running_balance
    ref_txs = (
        await db_session.scalars(
            select(DropshipperWalletTransaction).where(
                DropshipperWalletTransaction.entry_type == WalletEntryType.REFERRAL_BONUS.value
            )
        )
    ).all()
    assert len(ref_txs) == 2
    by_uid = {tx.dropshipper_id: tx for tx in ref_txs}
    assert by_uid[referrer_user.id].amount == 250
    assert by_uid[referrer_user.id].running_balance == 250
    assert by_uid[referee_user.id].amount == 100
    assert by_uid[referee_user.id].running_balance == 600

    # Verify partner notifications created for both
    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.type == "dropshipper_referral")
        )
    ).all()
    assert {n.user_id for n in notifs} == {referrer_user.id, referee_user.id}

    # Strict idempotency: repeated call credits nothing
    credited_again = await dropship_referral_service.maybe_credit_delivery_milestone(
        db_session, referee_user.id
    )
    await db_session.commit()
    assert credited_again is False
    await db_session.refresh(referrer_prof)
    await db_session.refresh(referee_prof)
    assert referrer_prof.available_balance == 250
    assert referee_prof.available_balance == 600

    # Partner referral summary endpoint reflects credited milestone
    summary_res = await client.get("/api/v1/dropshipper/referrals", headers=referrer_headers)
    assert summary_res.status_code == 200, summary_res.text
    summary = summary_res.json()
    assert summary["referral_code"] == "IMP-ALPHA1"
    assert summary["total_invited"] == 1
    assert summary["qualified_partners"] == 1
    assert summary["total_earned_bdt"] == 250
    assert summary["items"][0]["settled_delivered_orders"] == 5
    assert summary["items"][0]["delivery_bonus_status"] == "credited"
    assert summary["items"][0]["delivery_bonus_amount"] == 250

    # Admin referral overview endpoint reflects credited rewards
    admin_res = await client.get("/api/v1/admin/dropshipping/referrals", headers=auth_headers)
    assert admin_res.status_code == 200, admin_res.text
    admin_data = admin_res.json()
    assert admin_data["total_credited_bdt"] >= 350
    assert admin_data["credited_count"] >= 2


@pytest.mark.asyncio
async def test_first_paid_plan_bonus_monthly_and_yearly_and_no_double_credit(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    referrer_user, referrer_prof, _ = await _make_partner(
        client,
        db_session,
        email="plan-ref@example.com",
        phone="01730000201",
        shop_slug="plan-ref-shop",
        nid="2000000001",
        payout_account="01730000201",
        referral_code="IMP-PLAN01",
    )
    referee_m, _, _ = await _make_partner(
        client,
        db_session,
        email="plan-m@example.com",
        phone="01730000202",
        shop_slug="plan-m-shop",
        nid="2000000002",
        payout_account="01730000202",
        referred_by_id=referrer_user.id,
    )
    referee_y, _, _ = await _make_partner(
        client,
        db_session,
        email="plan-y@example.com",
        phone="01730000203",
        shop_slug="plan-y-shop",
        nid="2000000003",
        payout_account="01730000203",
        referred_by_id=referrer_user.id,
    )

    # Monthly 20% of ৳999 -> ROUND_HALF_UP(199.8) = ৳200
    ok_m = await dropship_referral_service.maybe_credit_first_paid_plan(
        db_session,
        referee_user_id=referee_m.id,
        paid_amount=999,
        billing_cycle="monthly",
        trigger_ref="TRX-M-1",
    )
    await db_session.commit()
    assert ok_m is True
    await db_session.refresh(referrer_prof)
    assert referrer_prof.available_balance == 200

    # Renewal for same referee -> zero double-credit
    ok_m2 = await dropship_referral_service.maybe_credit_first_paid_plan(
        db_session,
        referee_user_id=referee_m.id,
        paid_amount=999,
        billing_cycle="monthly",
        trigger_ref="TRX-M-2",
    )
    await db_session.commit()
    assert ok_m2 is False
    await db_session.refresh(referrer_prof)
    assert referrer_prof.available_balance == 200

    # Yearly 10% of ৳9990 -> ৳999
    ok_y = await dropship_referral_service.maybe_credit_first_paid_plan(
        db_session,
        referee_user_id=referee_y.id,
        paid_amount=9990,
        billing_cycle="yearly",
        trigger_ref="TRX-Y-1",
    )
    await db_session.commit()
    assert ok_y is True
    await db_session.refresh(referrer_prof)
    assert referrer_prof.available_balance == 200 + 999


@pytest.mark.asyncio
async def test_antifraud_blocks_shared_nid_phone_and_payout_account(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    referrer_user, referrer_prof, _ = await _make_partner(
        client,
        db_session,
        email="fraud-ref@example.com",
        phone="01730000301",
        shop_slug="fraud-ref-shop",
        nid="3000000001",
        payout_account="01730000399",
        referral_code="IMP-FRAUD1",
    )

    # Case 1: Shared NID
    ref_nid, _, _ = await _make_partner(
        client,
        db_session,
        email="fraud-nid@example.com",
        phone="01730000302",
        shop_slug="fraud-nid-shop",
        nid="3000000001",
        payout_account="01730000302",
        referred_by_id=referrer_user.id,
    )
    # Case 2: Shared phone (shop_phone)
    ref_phone, _, _ = await _make_partner(
        client,
        db_session,
        email="fraud-phone@example.com",
        phone="01730000303",
        shop_slug="fraud-phone-shop",
        nid="3000000003",
        payout_account="01730000303",
        referred_by_id=referrer_user.id,
    )
    ref_phone_prof = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == ref_phone.id)
    )
    assert ref_phone_prof is not None
    ref_phone_prof.shop_phone = "01730000301"
    await db_session.commit()

    # Case 3: Shared payout account
    ref_payout, _, _ = await _make_partner(
        client,
        db_session,
        email="fraud-payout@example.com",
        phone="01730000304",
        shop_slug="fraud-payout-shop",
        nid="3000000004",
        payout_account="01730000399",
        referred_by_id=referrer_user.id,
    )

    for uid in (ref_nid.id, ref_phone.id, ref_payout.id):
        credited = await dropship_referral_service.maybe_credit_first_paid_plan(
            db_session,
            referee_user_id=uid,
            paid_amount=999,
            billing_cycle="monthly",
            trigger_ref=f"TRX-{uid.hex[:6]}",
        )
        assert credited is False
    await db_session.commit()

    await db_session.refresh(referrer_prof)
    assert referrer_prof.available_balance == 0

    blocked = (
        await db_session.scalars(
            select(DropshipperReferralReward).where(
                DropshipperReferralReward.referrer_id == referrer_user.id,
                DropshipperReferralReward.status == ReferralRewardStatus.BLOCKED_FRAUD.value,
            )
        )
    ).all()
    assert len(blocked) == 3
    reasons = {r.fraud_reason for r in blocked}
    assert reasons == {"shared_nid", "shared_phone", "shared_payout_account"}
    assert all(r.amount_bdt == 0 and r.wallet_tx_id is None for r in blocked)

    # Admin audit filter shows blocked_fraud attempts
    admin_res = await client.get(
        "/api/v1/admin/dropshipping/referrals?status=blocked_fraud", headers=auth_headers
    )
    assert admin_res.status_code == 200, admin_res.text
    assert admin_res.json()["blocked_fraud_count"] >= 3


@pytest.mark.asyncio
async def test_dynamic_admin_settings_and_apply_referral_code_handling(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    referrer_user, referrer_prof, _ = await _make_partner(
        client,
        db_session,
        email="dyn-ref@example.com",
        phone="01730000401",
        shop_slug="dyn-ref-shop",
        nid="4000000001",
        payout_account="01730000401",
        referral_code="IMP-DYN001",
    )

    # Update settings dynamically via Admin PATCH
    patch_res = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={
            "referral_enabled": True,
            "referral_min_delivered_orders": 2,
            "referral_delivery_bonus_referrer": 400,
            "referral_delivery_bonus_referee": 150,
            "referral_plan_bonus_monthly_pct": 25,
            "referral_plan_bonus_yearly_pct": 15,
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    patched = patch_res.json()
    assert patched["referral_min_delivered_orders"] == 2
    assert patched["referral_delivery_bonus_referrer"] == 400
    assert patched["referral_delivery_bonus_referee"] == 150
    assert patched["referral_plan_bonus_monthly_pct"] == 25
    assert patched["referral_plan_bonus_yearly_pct"] == 15

    # Public check returns live dynamic values
    check_res = await client.get("/api/v1/dropshipper/referral-code/check?code=imp-dyn001")
    assert check_res.status_code == 200, check_res.text
    chk = check_res.json()
    assert chk["valid"] is True
    assert chk["referrer_shop_name"] == "Shop dyn-ref-shop"
    assert chk["referee_bonus_bdt"] == 150
    assert chk["min_delivered_orders"] == 2

    # Customer applies with invalid referral code -> succeeds gracefully with referred_by_id=None
    u_bad = User(
        email="bad-ref-apply@example.com",
        phone="01730000402",
        full_name="Bad Ref Applicant",
        password_hash=hash_password("RefPass123!"),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add(u_bad)
    await db_session.commit()
    login_bad = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": "01730000402", "password": "RefPass123!"},
    )
    bad_headers = {"Authorization": f"Bearer {login_bad.json()['access_token']}"}
    from tests.helpers_kyc import upload_test_nid_tokens

    bad_nid = await upload_test_nid_tokens(client, bad_headers)
    apply_bad = await client.post(
        "/api/v1/dropshipper/apply",
        headers=bad_headers,
        json={
            "shop_name": "Invalid Code Shop",
            "shop_phone": "01730000402",
            "nid_number": "4000000002",
            **bad_nid,
            "payout_method": "bkash",
            "payout_account_number": "01730000402",
            "policy_accepted": True,
            "referral_code": "IMP-DOESNOTEXIST",
        },
    )
    assert apply_bad.status_code == 201, apply_bad.text
    assert apply_bad.json()["referred_by_id"] is None

    # Customer applies with valid referral code -> referred_by_id linked
    u_good = User(
        email="good-ref-apply@example.com",
        phone="01730000403",
        full_name="Good Ref Applicant",
        password_hash=hash_password("RefPass123!"),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add(u_good)
    await db_session.commit()
    login_good = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": "01730000403", "password": "RefPass123!"},
    )
    good_headers = {"Authorization": f"Bearer {login_good.json()['access_token']}"}
    good_nid = await upload_test_nid_tokens(client, good_headers)
    apply_good = await client.post(
        "/api/v1/dropshipper/apply",
        headers=good_headers,
        json={
            "shop_name": "Valid Code Shop",
            "shop_phone": "01730000403",
            "nid_number": "4000000003",
            **good_nid,
            "payout_method": "bkash",
            "payout_account_number": "01730000403",
            "policy_accepted": True,
            "referral_code": "IMP-DYN001",
        },
    )
    assert apply_good.status_code == 201, apply_good.text
    assert apply_good.json()["referred_by_id"] == str(referrer_user.id)

    # Admin approves partner -> auto-generates unique referral_code
    prof_id = apply_good.json()["id"]
    approve_res = await client.post(
        f"/api/v1/admin/dropshipping/partners/{prof_id}/approve",
        headers=auth_headers,
    )
    assert approve_res.status_code == 200, approve_res.text
    assert approve_res.json()["referral_code"] is not None
    assert approve_res.json()["referral_code"].startswith("IMP-")

    # 2 deliveries (custom threshold) triggers custom amounts (400 / 150)
    await _seed_delivered_orders_with_pending_profit(db_session, u_good.id, 2, matured=True)
    await dropship_wallet_service.settle_matured_pending_profits(db_session, u_good.id)
    await db_session.commit()
    await db_session.refresh(referrer_prof)
    assert referrer_prof.available_balance == 400

    # Turn referral_enabled=False -> new rewards are not credited
    disable_res = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={"referral_enabled": False},
    )
    assert disable_res.status_code == 200
    credited_while_disabled = await dropship_referral_service.maybe_credit_first_paid_plan(
        db_session,
        referee_user_id=u_good.id,
        paid_amount=999,
        billing_cycle="monthly",
        trigger_ref="TRX-DISABLED",
    )
    assert credited_while_disabled is False
    await db_session.refresh(referrer_prof)
    assert referrer_prof.available_balance == 400
    # Re-enable for cleanliness
    s_row = await db_session.get(DropshippingSettings, 1)
    assert s_row is not None
    s_row.referral_enabled = True
    await db_session.commit()
