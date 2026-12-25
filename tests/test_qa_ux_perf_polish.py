"""Tests for QA UX & Performance Polish (backend):
1. Partner Order Detail endpoint accepts both UUID and order_number and returns
   full profit split, T+3 pending-profit unlock timestamp, RTO breakdown, and tracking.
2. True Dry-Run Simulation simulates affected partners even when Auto-Suspend is OFF,
   without suspending any partner.
3. Partner Warning Acknowledge records `acknowledged_at` idempotently and surfaces it
   in Admin Warning History.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshipperWalletTransaction,
    PayoutMethod,
    WalletBucket,
    WalletEntryType,
)
from app.models.order import Order, OrderOrigin, OrderSource, OrderStatus
from app.models.user import User, UserRole


async def _make_partner(
    client: AsyncClient,
    db: AsyncSession,
    *,
    email: str,
    phone: str,
    shop_slug: str,
    delivered_count: int = 0,
    returned_count: int = 0,
) -> tuple[User, DropshipperProfile, dict[str, str]]:
    user = User(
        email=email,
        phone=phone,
        full_name=f"Partner {shop_slug}",
        password_hash=hash_password("UxPolishPass123!"),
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
        nid_number="1234567890",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number=phone,
        payout_account_name=f"Owner {shop_slug}",
        delivered_count=delivered_count,
        returned_count=returned_count,
        approved_at=datetime.now(UTC),
    )
    db.add(prof)
    await db.commit()
    await db.refresh(user)
    await db.refresh(prof)

    login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": phone, "password": "UxPolishPass123!"},
    )
    assert login.status_code == 200, login.text
    return user, prof, {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.asyncio
async def test_partner_order_detail_supports_uuid_and_returns_unlock_and_rto_breakdown(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user, _prof, headers = await _make_partner(
        client,
        db_session,
        email="order-detail-ux@example.com",
        phone="01755551111",
        shop_slug="order-detail-ux",
    )

    unlock_dt = datetime.now(UTC) + timedelta(days=2)
    order = Order(
        number="IMP-UX-9001",
        dropshipper_id=user.id,
        channel="dropship",
        origin=OrderOrigin.OFFLINE.value,
        source=OrderSource.DIRECT.value,
        status=OrderStatus.DELIVERED.value,
        customer_name="Test Buyer",
        phone="01799990000",
        district="Dhaka",
        area="Mirpur",
        address="House 1, Road 2",
        delivery_zone="dhaka",
        subtotal=1500,
        shipping=70,
        total=1570,
        dropship_wholesale_total=1000,
        dropship_platform_fee=50,
        dropship_profit_amount=450,
        courier_name="Steadfast",
        tracking_number="SF-UX-12345",
    )
    db_session.add(order)
    await db_session.flush()

    db_session.add(
        DropshipperWalletTransaction(
            dropshipper_id=user.id,
            order_id=order.id,
            entry_type=WalletEntryType.CREDIT_PENDING.value,
            amount=450,
            balance_bucket=WalletBucket.PENDING.value,
            running_balance=450,
            unlock_at=unlock_dt,
            idempotency_key=f"ux-order-pending-{uuid.uuid4().hex}",
            note="Delivered profit pending T+3 unlock",
        )
    )
    await db_session.commit()

    # Lookup by UUID (used by /dropshipper/orders/[id])
    res_by_id = await client.get(f"/api/v1/dropshipper/orders/{order.id}", headers=headers)
    assert res_by_id.status_code == 200, res_by_id.text
    body = res_by_id.json()
    assert body["id"] == str(order.id)
    assert body["number"] == "IMP-UX-9001"
    assert body["profit_amount"] == 450
    assert body["profit_status"] == "pending"
    assert body["profit_unlock_at"] is not None
    assert body["rto_debit_amount"] == 0
    assert len(body["wallet_entries"]) == 1
    assert body["tracking"]["courier_name"] == "Steadfast"
    assert body["tracking"]["tracking_number"] == "SF-UX-12345"

    # Lookup by order_number still works identically
    res_by_num = await client.get("/api/v1/dropshipper/orders/IMP-UX-9001", headers=headers)
    assert res_by_num.status_code == 200
    assert res_by_num.json()["id"] == str(order.id)


@pytest.mark.asyncio
async def test_dry_run_risk_check_simulates_affected_partners_even_when_auto_suspend_off(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Ensure auto_suspend_enabled is OFF (default), min_orders=10, max_rto=40%
    patch_res = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={
            "auto_suspend_enabled": False,
            "auto_suspend_min_orders": 10,
            "auto_suspend_max_rto_percent": 40,
        },
    )
    assert patch_res.status_code == 200, patch_res.text

    _user, risky_prof, _headers = await _make_partner(
        client,
        db_session,
        email="risky-sim@example.com",
        phone="01755552222",
        shop_slug="risky-sim-shop",
        delivered_count=5,
        returned_count=7,  # 12 completed, 58.33% RTO >= 40%
    )

    dry_res = await client.post(
        "/api/v1/admin/dropshipping/risk/evaluate-auto-suspend",
        headers=auth_headers,
        params={"dry_run": "true"},
    )
    assert dry_res.status_code == 200, dry_res.text
    data = dry_res.json()
    assert data["enabled"] is False
    assert data["dry_run"] is True
    assert data["simulation_only"] is True
    assert data["evaluated_count"] >= 1
    assert str(risky_prof.id) in data["suspended_partner_ids"]
    matched = [p for p in data["affected_partners"] if p["profile_id"] == str(risky_prof.id)]
    assert len(matched) == 1
    assert matched[0]["shop_name"] == "Shop risky-sim-shop"
    assert matched[0]["rto_percent"] > 50.0

    # Verify partner was NOT actually suspended
    await db_session.refresh(risky_prof)
    assert risky_prof.status == DropshipperStatus.APPROVED.value


@pytest.mark.asyncio
async def test_partner_warning_acknowledge_records_timestamp_in_admin_history(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    _user, prof, partner_headers = await _make_partner(
        client,
        db_session,
        email="warn-ack@example.com",
        phone="01755553333",
        shop_slug="warn-ack-shop",
    )

    send_res = await client.post(
        f"/api/v1/admin/dropshipping/partners/{prof.id}/warnings",
        headers=auth_headers,
        json={
            "severity": "warning",
            "reason_code": "high_rto",
            "title": "RTO Notice",
            "message": "Please call buyers to confirm orders.",
        },
    )
    assert send_res.status_code == 201, send_res.text
    warning_id = send_res.json()["id"]
    assert send_res.json()["acknowledged_at"] is None

    # Partner acknowledges warning
    ack_res = await client.post(
        f"/api/v1/dropshipper/warnings/{warning_id}/acknowledge",
        headers=partner_headers,
    )
    assert ack_res.status_code == 200, ack_res.text
    first_ack = ack_res.json()["acknowledged_at"]
    assert first_ack is not None

    # Second call is idempotent (preserves original timestamp)
    ack_again = await client.post(
        f"/api/v1/dropshipper/warnings/{warning_id}/acknowledge",
        headers=partner_headers,
    )
    assert ack_again.status_code == 200
    assert ack_again.json()["acknowledged_at"] == first_ack

    # Admin Warning History exposes acknowledged_at
    hist = await client.get(
        f"/api/v1/admin/dropshipping/partners/{prof.id}/warnings",
        headers=auth_headers,
    )
    assert hist.status_code == 200
    assert hist.json()["items"][0]["acknowledged_at"] == first_ack
