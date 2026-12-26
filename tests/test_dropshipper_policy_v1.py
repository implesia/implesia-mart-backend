"""Tests for Dropshipper Policy v1.0 defaults, RTO Trusted guard, policy acceptance,
Business 100 cap soft-hide, and configurable MFS payout fee.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_hybrid import DropshipperExternalProduct
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import DropshipperPlan, DropshipperSubscription
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshippingSettings,
    PayoutMethod,
)
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.services import dropship_subscription_service, dropship_wallet_service


async def _make_user(
    db: AsyncSession,
    *,
    email: str,
    phone: str,
    role: str = UserRole.CUSTOMER.value,
    client: AsyncClient | None = None,
) -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        phone=phone,
        full_name="Policy Test User",
        password_hash=hash_password("PolicyPass123!"),
        role=role,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    if client is None:
        return user, {}
    login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": "PolicyPass123!"},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_policy_v1_defaults_and_business_plan_caps(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    res = await client.get("/api/v1/admin/dropshipping/settings", headers=auth_headers)
    assert res.status_code == 200, res.text
    s = res.json()
    assert s["negative_wallet_limit"] == -300
    assert s["new_seller_max_active_orders"] == 5
    assert s["subscription_grace_days"] == 7
    assert s["auto_suspend_min_orders"] == 15
    assert s["trusted_max_rto_percent"] == 30
    assert s["min_withdrawal_amount"] == 500
    assert s["auto_suspend_enabled"] is False
    assert s["risk_require_advance_on_high"] is False
    assert s["mfs_payout_fee_type"] == "percent"
    assert s["mfs_payout_fee_value"] == 0.0
    assert s["bank_payout_fee_flat"] == 0

    plans_res = await client.get("/api/v1/public/dropshipping/plans")
    assert plans_res.status_code == 200, plans_res.text
    plans = {p["slug"]: p for p in plans_res.json()["items"]}
    biz = plans["business"]
    assert biz["max_external_products"] == 100
    assert biz["monthly_price"] == 999
    assert biz["yearly_price"] == 9990
    assert biz["max_templates"] == 5
    assert biz["max_landing_pages"] is None
    assert biz["allow_priority_support"] is False
    assert biz["allow_own_courier_api"] is False


@pytest.mark.asyncio
async def test_apply_requires_policy_acceptance_and_stores_metadata(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, headers = await _make_user(
        db_session, email="policy-apply@example.com", phone="01710000101", client=client
    )
    base_payload = {
        "shop_name": "Policy Checked Shop",
        "shop_phone": "01710000101",
        "shop_address": "Dhaka",
        "nid_number": "1234567890",
        "payout_method": "bkash",
        "payout_account_number": "01710000101",
        "payout_account_name": "Policy User",
    }

    # Omitted policy_accepted -> rejected 422
    res_omitted = await client.post("/api/v1/dropshipper/apply", headers=headers, json=base_payload)
    assert res_omitted.status_code == 422
    assert res_omitted.json()["error"]["code"] == "policy_not_accepted"

    # Explicit False -> rejected 422
    res_false = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={**base_payload, "policy_accepted": False},
    )
    assert res_false.status_code == 422
    assert res_false.json()["error"]["code"] == "policy_not_accepted"

    # Accepted True -> succeeds & stores version + UTC timestamp
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)
    res_ok = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={**base_payload, **nid_tokens, "policy_accepted": True, "policy_version": "v1.0"},
    )
    assert res_ok.status_code == 201, res_ok.text
    body = res_ok.json()
    assert body["policy_version"] == "v1.0"
    assert body["policy_accepted_at"] is not None


@pytest.mark.asyncio
async def test_trusted_promotion_enforces_max_rto_percent(
    db_session: AsyncSession,
) -> None:
    user_high_rto, _ = await _make_user(
        db_session, email="rto-high@example.com", phone="01710000102"
    )
    user_low_rto, _ = await _make_user(db_session, email="rto-low@example.com", phone="01710000103")

    # Partner A: 4 delivered + 3 returned; 5th delivery => 3/8 = 37.5% > 30% -> stays NEW
    prof_high = DropshipperProfile(
        user_id=user_high_rto.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_slug="rto-high-shop",
        shop_name="RTO High Shop",
        shop_phone="01710000102",
        nid_number="1234567891",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01710000102",
        delivered_count=4,
        returned_count=3,
    )
    # Partner B: 4 delivered + 2 returned; 5th delivery => 2/7 = 28.57% <= 30% -> TRUSTED
    prof_low = DropshipperProfile(
        user_id=user_low_rto.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_slug="rto-low-shop",
        shop_name="RTO Low Shop",
        shop_phone="01710000103",
        nid_number="1234567892",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01710000103",
        delivered_count=4,
        returned_count=2,
    )
    db_session.add_all([prof_high, prof_low])
    await db_session.flush()

    order_high = Order(
        number=f"IM-RTOH-{uuid.uuid4().hex[:6].upper()}",
        source="direct",
        customer_name="Cust A",
        phone="01700000001",
        district="Dhaka",
        area="Dhanmondi",
        address="Dhaka",
        delivery_zone="inside_dhaka",
        payment_method="cod",
        status=OrderStatus.DELIVERED.value,
        subtotal=1000,
        shipping=80,
        total=1080,
        dropshipper_id=user_high_rto.id,
        dropship_profit_amount=200,
    )
    order_low = Order(
        number=f"IM-RTOL-{uuid.uuid4().hex[:6].upper()}",
        source="direct",
        customer_name="Cust B",
        phone="01700000002",
        district="Dhaka",
        area="Dhanmondi",
        address="Dhaka",
        delivery_zone="inside_dhaka",
        payment_method="cod",
        status=OrderStatus.DELIVERED.value,
        subtotal=1000,
        shipping=80,
        total=1080,
        dropshipper_id=user_low_rto.id,
        dropship_profit_amount=200,
    )
    db_session.add_all([order_high, order_low])
    await db_session.commit()

    await dropship_wallet_service.on_dropship_order_delivered(db_session, order_high)
    await dropship_wallet_service.on_dropship_order_delivered(db_session, order_low)
    await db_session.commit()
    await db_session.refresh(prof_high)
    await db_session.refresh(prof_low)

    assert prof_high.delivered_count == 5
    assert prof_high.tier == DropshipperTier.NEW.value
    assert prof_low.delivered_count == 5
    assert prof_low.tier == DropshipperTier.TRUSTED.value


@pytest.mark.asyncio
async def test_business_100_cap_soft_hides_over_limit_without_deleting(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await dropship_subscription_service.ensure_default_plans(db_session)
    biz_plan = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "business")
    )
    assert biz_plan is not None
    assert biz_plan.max_external_products == 100

    user, headers = await _make_user(
        db_session, email="biz-cap@example.com", phone="01710000104", client=client
    )
    prof = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug="biz-cap-shop",
        shop_name="Biz Cap Shop",
        shop_phone="01710000104",
        nid_number="1234567893",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01710000104",
    )
    db_session.add(prof)
    await db_session.flush()
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=user.id,
            plan_id=biz_plan.id,
            status="active",
        )
    )
    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=prof.id,
        slug="biz-cap-shop",
        is_published=True,
    )
    db_session.add(store)
    await db_session.flush()
    # Seed 101 active external products directly (e.g., pre-existing before 100 cap)
    for i in range(101):
        db_session.add(
            DropshipperExternalProduct(
                dropshipper_id=user.id,
                store_id=store.id,
                title=f"External Item {i}",
                slug=f"ext-item-{i}-{uuid.uuid4().hex[:4]}",
                price=500,
                is_active=True,
            )
        )
    await db_session.commit()

    # List preserves all 101 rows (zero deletion) and flags 1 row hidden_over_plan_limit
    list_res = await client.get("/api/v1/dropshipper/external-products?limit=200", headers=headers)
    assert list_res.status_code == 200, list_res.text
    items = list_res.json()["items"]
    assert len(items) == 101
    hidden = [it for it in items if it["hidden_over_plan_limit"]]
    assert len(hidden) == 1

    # Creating a 102nd external product is blocked with plan limit error
    create_res = await client.post(
        "/api/v1/dropshipper/external-products",
        headers=headers,
        json={"title": "Overflow Item", "price": 500},
    )
    assert create_res.status_code == 403


@pytest.mark.asyncio
async def test_configurable_mfs_and_bank_payout_fees(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Configure 1.85% MFS fee, Bank free (0)
    patch_res = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={
            "mfs_payout_fee_type": "percent",
            "mfs_payout_fee_value": 1.85,
            "bank_payout_fee_flat": 0,
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    assert patch_res.json()["mfs_payout_fee_value"] == 1.85

    user, headers = await _make_user(
        db_session, email="fee-partner@example.com", phone="01710000105", client=client
    )
    prof = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug="fee-partner-shop",
        shop_name="Fee Partner Shop",
        shop_phone="01710000105",
        nid_number="1234567894",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01710000105",
        payout_account_name="Fee Partner",
        available_balance=5000,
    )
    db_session.add(prof)
    await db_session.commit()

    # Add saved verified Bank method + bKash method
    bkash_m = await client.post(
        "/api/v1/dropshipper/payout-methods",
        headers=headers,
        json={
            "method": "bkash",
            "account_name": "Fee Partner",
            "account_number": "01710000105",
        },
    )
    bank_m = await client.post(
        "/api/v1/dropshipper/payout-methods",
        headers=headers,
        json={
            "method": "bank",
            "account_name": "Fee Partner",
            "account_number": "1234567890123",
            "bank_name": "Dutch-Bangla Bank",
            "branch_name": "Dhanmondi",
        },
    )
    assert bkash_m.status_code == 201, bkash_m.text
    assert bank_m.status_code == 201, bank_m.text

    # Backdate created_at beyond 48h security cooldown so this test isolates fee math
    from datetime import UTC, datetime, timedelta

    from app.models.dropshipping import DropshipperPayoutMethod

    old_ts = datetime.now(UTC) - timedelta(hours=49)
    for mid in (bkash_m.json()["id"], bank_m.json()["id"]):
        row = await db_session.get(DropshipperPayoutMethod, uuid.UUID(mid))
        assert row is not None
        row.created_at = old_ts
        row.is_verified = True
    await db_session.commit()

    # Wallet summary exposes fee config
    w_res = await client.get("/api/v1/dropshipper/wallet", headers=headers)
    assert w_res.status_code == 200
    w = w_res.json()
    assert w["mfs_payout_fee_type"] == "percent"
    assert w["mfs_payout_fee_value"] == 1.85
    assert w["bank_payout_fee_flat"] == 0

    # bKash ৳1000 => 1.85% = ৳19 fee, ৳981 net
    p_bkash = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=headers,
        json={"amount": 1000, "payout_method_id": bkash_m.json()["id"]},
    )
    assert p_bkash.status_code == 201, p_bkash.text
    pb = p_bkash.json()
    assert pb["amount"] == 1000
    assert pb["payout_fee_amount"] == 19
    assert pb["net_payout_amount"] == 981

    # Bank ৳1000 => ৳0 fee, ৳1000 net
    p_bank = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=headers,
        json={"amount": 1000, "payout_method_id": bank_m.json()["id"]},
    )
    assert p_bank.status_code == 201, p_bank.text
    pbk = p_bank.json()
    assert pbk["amount"] == 1000
    assert pbk["payout_fee_amount"] == 0
    assert pbk["net_payout_amount"] == 1000

    # Flat MFS fee = ৳25
    settings_row = await db_session.get(DropshippingSettings, 1)
    assert settings_row is not None
    settings_row.mfs_payout_fee_type = "flat"
    settings_row.mfs_payout_fee_value = Decimal("25")
    await db_session.commit()

    p_flat = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=headers,
        json={"amount": 1000, "payout_method_id": bkash_m.json()["id"]},
    )
    assert p_flat.status_code == 201, p_flat.text
    pf = p_flat.json()
    assert pf["payout_fee_amount"] == 25
    assert pf["net_payout_amount"] == 975

    # Admin payouts list exposes fee & net columns
    admin_list = await client.get("/api/v1/admin/dropshipping/payouts", headers=auth_headers)
    assert admin_list.status_code == 200
    by_id = {item["id"]: item for item in admin_list.json()["items"]}
    assert by_id[pb["id"]]["payout_fee_amount"] == 19
    assert by_id[pb["id"]]["net_payout_amount"] == 981
    assert by_id[pbk["id"]]["payout_fee_amount"] == 0
    assert by_id[pbk["id"]]["net_payout_amount"] == 1000
