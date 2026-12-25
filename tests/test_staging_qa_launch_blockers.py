"""Tests for Staging QA Launch Blockers (backend):
1. Live 48h payout cooldown enforcement on new/edited payout methods (older verified unaffected).
2. Partner risk-check authorization for offline order creation + newly created offline orders.
3. Live public dropshipping settings for /dropshipper/policy (cutoff, fees, min withdrawal).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipping import (
    DropshipperPayoutMethod,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    PayoutMethod,
)
from app.models.order import Order, OrderOrigin, OrderSource, OrderStatus
from app.models.user import User, UserRole


async def _make_approved_partner(
    client: AsyncClient,
    db: AsyncSession,
    *,
    email: str,
    phone: str,
    shop_slug: str,
    available_balance: int = 5000,
) -> tuple[User, DropshipperProfile, dict[str, str]]:
    user = User(
        email=email,
        phone=phone,
        full_name=f"QA Blocker {shop_slug}",
        password_hash=hash_password("BlockerPass123!"),
        role=UserRole.DROPSHIPPER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    old_approved = datetime.now(UTC) - timedelta(days=10)
    prof = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug=shop_slug,
        shop_name=f"Shop {shop_slug}",
        shop_phone=phone,
        contact_email=email,
        nid_number="1234567890",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number=phone,
        payout_account_name="Old Verified Owner",
        available_balance=available_balance,
        approved_at=old_approved,
    )
    db.add(prof)
    await db.commit()
    await db.refresh(user)
    await db.refresh(prof)

    login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": "BlockerPass123!"},
    )
    assert login.status_code == 200, login.text
    return user, prof, {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.asyncio
async def test_new_payout_method_enforces_live_cooldown_while_older_method_works(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    user, _prof, partner_headers = await _make_approved_partner(
        client,
        db_session,
        email="cooldown-qa@example.com",
        phone="01740000101",
        shop_slug="cooldown-qa-shop",
    )

    # First list auto-seeds the legacy approved payout account -> NOT in cooldown
    list_res = await client.get("/api/v1/dropshipper/payout-methods", headers=partner_headers)
    assert list_res.status_code == 200, list_res.text
    seeded = list_res.json()["items"][0]
    assert seeded["is_verified"] is True
    assert seeded["in_cooldown"] is False
    assert seeded["cooldown_remaining_seconds"] == 0

    # Add a brand new Nagad payout method -> MUST be in 48h cooldown, NOT immediately verified
    add_res = await client.post(
        "/api/v1/dropshipper/payout-methods",
        headers=partner_headers,
        json={
            "method": "nagad",
            "account_name": "New Nagad",
            "account_number": "01840000101",
        },
    )
    assert add_res.status_code == 201, add_res.text
    new_pm = add_res.json()
    assert new_pm["is_verified"] is False
    assert new_pm["in_cooldown"] is True
    assert new_pm["cooldown_remaining_seconds"] > 47 * 3600
    assert new_pm["cooldown_ends_at"] is not None

    # Withdrawal to the new Nagad method is blocked with 422 payout_method_cooldown
    blocked = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=partner_headers,
        json={"amount": 1000, "payout_method_id": new_pm["id"]},
    )
    assert blocked.status_code == 422, blocked.text
    body = blocked.json()
    assert body.get("code") == "payout_method_cooldown" or "cooldown" in str(body).lower()

    # Older verified seeded method still works without cooldown block!
    ok_old = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=partner_headers,
        json={"amount": 1000, "payout_method_id": seeded["id"]},
    )
    assert ok_old.status_code == 201, ok_old.text

    # Toggling default on older verified method does NOT reset its cooldown
    def_res = await client.post(
        f"/api/v1/dropshipper/payout-methods/{seeded['id']}/default",
        headers=partner_headers,
    )
    assert def_res.status_code == 200, def_res.text
    assert def_res.json()["in_cooldown"] is False
    assert def_res.json()["is_verified"] is True

    # Live admin cooldown change (e.g. 2h) unlocks a 3-hour-old payout method immediately
    new_row = await db_session.get(DropshipperPayoutMethod, uuid.UUID(new_pm["id"]))
    assert new_row is not None
    new_row.created_at = datetime.now(UTC) - timedelta(hours=3)
    await db_session.commit()

    patch_res = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={"payout_account_change_cooldown_hours": 2},
    )
    assert patch_res.status_code == 200, patch_res.text

    ok_unlocked = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=partner_headers,
        json={"amount": 1000, "payout_method_id": new_pm["id"]},
    )
    assert ok_unlocked.status_code == 201, ok_unlocked.text

    # Restore default 48h cooldown
    await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={"payout_account_change_cooldown_hours": 48},
    )
    assert user.id is not None


@pytest.mark.asyncio
async def test_risk_check_authorizes_offline_order_context_and_newly_created_orders(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "dropship_fraud_check_own_phones_only", True)

    user, _prof, partner_headers = await _make_approved_partner(
        client,
        db_session,
        email="risk-qa@example.com",
        phone="01740000201",
        shop_slug="risk-qa-shop",
    )

    # Default context="order" rejects unowned phone with 403
    unowned = await client.get(
        "/api/v1/dropshipper/risk-check?phone=01988887777",
        headers=partner_headers,
    )
    assert unowned.status_code == 403, unowned.text

    # Offline order form context="offline_order" succeeds (200) for approved partner
    offline_ctx = await client.get(
        "/api/v1/dropshipper/risk-check?phone=01988887777&context=offline_order",
        headers=partner_headers,
    )
    assert offline_ctx.status_code == 200, offline_ctx.text
    assert offline_ctx.json()["risk_level"] in ("unknown", "low", "medium", "high")

    # After creating an offline order (with hyphenated phone), context="order" returns 200
    db_session.add(
        Order(
            number=f"IM-OFF-{uuid.uuid4().hex[:6].upper()}",
            source=OrderSource.DIRECT.value,
            origin=OrderOrigin.OFFLINE.value,
            channel="dropship",
            status=OrderStatus.NEW.value,
            customer_name="Offline Buyer",
            phone="019-8888-7777",
            district="Dhaka",
            area="Mirpur",
            address="Road 2",
            delivery_zone="inside",
            subtotal=900,
            shipping=70,
            total=970,
            due_amount=970,
            dropshipper_id=user.id,
        )
    )
    await db_session.commit()

    owned_after = await client.get(
        "/api/v1/dropshipper/risk-check?phone=01988887777",
        headers=partner_headers,
    )
    assert owned_after.status_code == 200, owned_after.text


@pytest.mark.asyncio
async def test_public_dropshipping_settings_exposes_live_policy_and_referral_values(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    patch_res = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={
            "payout_cutoff_hour_dhaka": 16,
            "min_withdrawal_amount": 750,
            "mfs_payout_fee_type": "flat",
            "mfs_payout_fee_value": 15,
            "bank_payout_fee_flat": 10,
            "payout_account_change_cooldown_hours": 36,
        },
    )
    assert patch_res.status_code == 200, patch_res.text

    pub_res = await client.get("/api/v1/public/dropshipping/settings")
    assert pub_res.status_code == 200, pub_res.text
    pub = pub_res.json()
    assert pub["payout_cutoff_hour_dhaka"] == 16
    assert pub["min_withdrawal_amount"] == 750
    assert pub["mfs_payout_fee_type"] == "flat"
    assert pub["mfs_payout_fee_value"] == 15.0
    assert pub["bank_payout_fee_flat"] == 10
    assert pub["payout_account_change_cooldown_hours"] == 36
    assert pub["referral_min_delivered_orders"] >= 1
    assert pub["referral_delivery_bonus_referrer"] >= 0
    assert pub["referral_delivery_bonus_referee"] >= 0
    assert pub["referral_plan_bonus_monthly_pct"] >= 0
    assert pub["referral_plan_bonus_yearly_pct"] >= 0
