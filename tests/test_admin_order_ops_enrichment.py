"""Admin order ops enrichment: partner, wallet, F1 courier risk, and closure reason."""

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.courier_check import CourierCheckResult
from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    WalletBucket,
    WalletEntryType,
)
from app.models.order import ActivityAction, Order, OrderActivity
from app.models.user import User, UserRole
from tests.test_order_admin import DESK, _enter
from tests.test_products import _create


async def _seed_partner(
    db: AsyncSession,
    *,
    plan_slug: str = "business",
    plan_name: str = "Business",
) -> tuple[User, DropshipperProfile]:
    user = User(
        email=f"partner-{uuid.uuid4().hex[:8]}@example.com",
        password_hash=hash_password("Pass1234!"),
        full_name="Md. Rafiqul Islam",
        phone="01911223344",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"gadget-bangla-{uuid.uuid4().hex[:6]}",
        shop_name="Gadget Bangla BD",
        shop_phone="01911223344",
        nid_number="1234567890",
    )
    db.add(profile)
    await db.flush()

    plan = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == plan_slug))
    if plan is None:
        plan = DropshipperPlan(slug=plan_slug, name=plan_name, monthly_price=999, yearly_price=9990)
        db.add(plan)
        await db.flush()

    sub = DropshipperSubscription(
        dropshipper_id=user.id,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE.value,
    )
    db.add(sub)
    await db.commit()
    return user, profile


async def test_admin_order_enrichment_partner_wallet_risk_and_pricing_review(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    product = await _create(
        client, auth_headers, title="Heater 2000W", price=1400, quantity=5, cost_price="900.00"
    )
    created = await _enter(client, auth_headers, product["id"], phone="01711223344")
    order_id = uuid.UUID(created["id"])

    partner_user, profile = await _seed_partner(db_session)

    # Attach dropship fields + pricing-review hold + pending wallet tx + cached courier check
    order = await db_session.get(Order, order_id)
    assert order is not None
    order.dropshipper_id = partner_user.id
    order.channel = "dropship"
    order.partner_fulfillment_status = "pending_partner"
    order.dropship_wholesale_total = 1000
    order.dropship_profit_amount = 350
    order.dropship_platform_fee = 50
    order.white_label_shop_name = "Gadget Bangla BD"
    order.white_label_shop_phone = "01911223344"

    db_session.add(
        OrderActivity(
            order_id=order_id,
            actor_user_id=None,
            action=ActivityAction.NOTE_CHANGED.value,
            summary="Held for pricing review",
            detail={
                "needs_admin_review": True,
                "reason": "Effective selling price below min floor after coupon",
            },
        )
    )
    tx = DropshipperWalletTransaction(
        dropshipper_id=partner_user.id,
        order_id=order_id,
        entry_type=WalletEntryType.CREDIT_PENDING.value,
        amount=350,
        balance_bucket=WalletBucket.PENDING.value,
        unlock_at=datetime.now(UTC) + timedelta(days=3),
        idempotency_key=f"pending:{order_id}",
        note="Profit pending T+3 unlock",
    )
    db_session.add(tx)
    db_session.add(
        CourierCheckResult(
            phone="01711223344",
            provider="steadfast",
            payload={
                "status": "ok",
                "total_parcels": 10,
                "delivered": 9,
                "returned_or_cancelled": 1,
            },
            checked_at=datetime.now(UTC),
        )
    )
    await db_session.commit()

    # Verify on GET detail
    detail_resp = await client.get(f"{DESK}/{order_id}", headers=auth_headers)
    assert detail_resp.status_code == 200, detail_resp.text
    body = detail_resp.json()

    assert body["partner_summary"]["profile_id"] == str(profile.id)
    assert body["partner_summary"]["partner_name"] == "Md. Rafiqul Islam"
    assert body["partner_summary"]["partner_phone"] == "01911223344"
    assert body["partner_summary"]["partner_plan"] == "Business"
    assert body["partner_summary"]["kyc_verified"] is True
    assert body["partner_summary"]["profile_url"] == f"/admin/dropshipping/partners/{profile.id}"

    assert body["wallet_settlement"]["status"] == "pending"
    assert body["wallet_settlement"]["pricing_review_required"] is True
    assert "min floor" in body["wallet_settlement"]["pricing_review_reason"]
    assert body["wallet_settlement"]["ledger_entry_id"] == str(tx.id)

    assert body["courier_risk_summary"]["risk_level"] == "low"
    assert body["courier_risk_summary"]["overall_success_rate"] == 90.0
    assert body["courier_risk_summary"]["total_parcels"] == 10
    assert body["courier_risk_summary"]["providers"][0]["name"] == "Steadfast"

    # Verify same fields appear batched on GET list
    list_resp = await client.get(f"{DESK}?page=1&page_size=20", headers=auth_headers)
    assert list_resp.status_code == 200, list_resp.text
    listed = next(item for item in list_resp.json()["items"] if item["id"] == str(order_id))
    assert listed["partner_summary"]["shop_name"] == "Gadget Bangla BD"
    assert listed["wallet_settlement"]["pricing_review_required"] is True
    assert listed["courier_risk_summary"]["overall_success_rate"] == 90.0

    # Approving pricing review clears pricing_review_required immediately
    approve_resp = await client.post(
        f"{DESK}/{order_id}/approve-pricing-review", headers=auth_headers
    )
    assert approve_resp.status_code == 200, approve_resp.text
    approved = approve_resp.json()
    assert approved["needs_admin_review"] is False
    assert approved["wallet_settlement"]["pricing_review_required"] is False


async def test_closure_reason_on_cancel_and_wallet_clawback_on_return(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    product = await _create(
        client, auth_headers, title="Kettle 2L", price=700, quantity=5, cost_price="450.00"
    )
    created = await _enter(client, auth_headers, product["id"], phone="01811223355")
    order_id = created["id"]

    cancel_resp = await client.patch(
        f"{DESK}/{order_id}",
        headers=auth_headers,
        json={
            "status": "cancelled",
            "status_reason": "Customer switched off phone during confirmation",
        },
    )
    assert cancel_resp.status_code == 200, cancel_resp.text
    cancelled = cancel_resp.json()
    assert cancelled["closure_reason"] is not None
    assert cancelled["closure_reason"]["type"] == "cancelled"
    assert cancelled["closure_reason"]["label"] == "Customer switched off phone during confirmation"

    # Also verify clawed_back wallet status takes precedence over pending credit
    partner_user, _profile = await _seed_partner(db_session, plan_slug="growth", plan_name="Growth")
    order_uuid = uuid.UUID(order_id)
    order = await db_session.get(Order, order_uuid)
    assert order is not None
    order.dropshipper_id = partner_user.id
    db_session.add(
        DropshipperWalletTransaction(
            dropshipper_id=partner_user.id,
            order_id=order_uuid,
            entry_type=WalletEntryType.PROFIT_CLAWBACK.value,
            amount=-130,
            balance_bucket=WalletBucket.AVAILABLE.value,
            idempotency_key=f"clawback:{order_uuid}",
            note="RTO return shipping deducted",
        )
    )
    await db_session.commit()

    refetched = await client.get(f"{DESK}/{order_id}", headers=auth_headers)
    assert refetched.status_code == 200
    assert refetched.json()["wallet_settlement"]["status"] == "clawed_back"
    assert refetched.json()["wallet_settlement"]["note"] == "RTO return shipping deducted"
