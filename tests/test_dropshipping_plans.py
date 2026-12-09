"""Phase 39 tests: SaaS plans, wallet auto-renew, 7/3/1d warnings, 3d grace & soft downgrade."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import DropshipperSubscription
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshippingSettings,
    PayoutMethod,
)
from app.models.notification import CustomerNotification
from app.models.product import Product, StockStatus
from app.models.user import User
from app.schemas.user import UserCreate
from app.services import dropship_subscription_service, user_service
from tests.conftest import TEST_PASSWORD


async def _login_customer(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _make_partner(
    db: AsyncSession, *, email: str, slug: str, balance: int = 0
) -> tuple[User, DropshipperProfile]:
    settings_row = await db.get(DropshippingSettings, 1)
    if settings_row is None:
        settings_row = DropshippingSettings(id=1, enabled=True, min_withdrawal_amount=200)
        db.add(settings_row)
    else:
        settings_row.enabled = True
        settings_row.min_withdrawal_amount = 200

    user = await user_service.create_user(
        db,
        UserCreate(
            email=email,
            password=TEST_PASSWORD,
            full_name=f"Partner {slug}",
            role="dropshipper",
        ),
    )
    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug=slug,
        shop_name=f"Shop {slug}",
        shop_phone="01711000099",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01711000099",
        available_balance=balance,
    )
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return user, profile


async def test_public_plans_and_admin_cache_invalidation(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    r1 = await client.get("/api/v1/public/dropshipping/plans")
    assert r1.status_code == 200
    items = r1.json()["items"]
    assert [p["slug"] for p in items] == ["starter", "growth", "business"]
    growth = items[1]
    assert growth["monthly_price"] == 499

    # Admin updates Growth price -> public cache immediately invalidated
    r_upd = await client.patch(
        f"/api/v1/admin/dropshipping/plans/{growth['id']}",
        headers=auth_headers,
        json={"monthly_price": 599},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["monthly_price"] == 599

    r2 = await client.get("/api/v1/public/dropshipping/plans")
    assert r2.status_code == 200
    assert r2.json()["items"][1]["monthly_price"] == 599


async def test_wallet_subscribe_warnings_autorenew_grace_and_soft_downgrade(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user, profile = await _make_partner(
        db_session, email="sub-life@example.com", slug="sub-life", balance=1200
    )
    user_id = user.id
    profile_id = profile.id
    headers = await _login_customer(client, "sub-life@example.com")

    # Seed an Implesia dropship product to prove Implesia orders stay unblocked on soft downgrade
    imp_prod = Product(
        slug="imp-sub-watch",
        title="Implesia Watch",
        subtitle="Sub test",
        price=1500,
        cost_price=700,
        quantity=10,
        status=StockStatus.AVAILABLE.value,
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        min_sell_price=1100,
        max_sell_price=2500,
        weight_grams=400,
        content={},
    )
    db_session.add(imp_prod)
    await db_session.commit()
    imp_prod_id = imp_prod.id

    plans = (await client.get("/api/v1/public/dropshipping/plans")).json()["items"]
    growth_id = next(p["id"] for p in plans if p["slug"] == "growth")

    # 1. Instant wallet subscribe to Growth (৳499)
    r_sub = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers=headers,
        json={"plan_id": growth_id, "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r_sub.status_code == 200, r_sub.text
    assert r_sub.json()["plan"]["slug"] == "growth"

    fresh_prof = await db_session.get(DropshipperProfile, profile_id)
    assert fresh_prof is not None
    assert fresh_prof.available_balance == 1200 - 499  # 701

    # 2. 7-day, 3-day, 1-day warning deduplication
    sub_row = await db_session.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user_id)
    )
    assert sub_row is not None
    base_end = datetime.now(UTC) + timedelta(days=30)
    sub_row.current_period_end = base_end
    sub_row.grace_ends_at = base_end + timedelta(days=3)
    await db_session.commit()

    # Check at T-6d twice -> only 1 warning notification created
    before_notifs = int(
        await db_session.scalar(
            select(func.count(CustomerNotification.id)).where(
                CustomerNotification.user_id == user_id
            )
        )
        or 0
    )
    await dropship_subscription_service.resolve_effective_plan(
        db_session, user_id, now=base_end - timedelta(days=6)
    )
    await dropship_subscription_service.resolve_effective_plan(
        db_session, user_id, now=base_end - timedelta(days=5)
    )
    after_7d = int(
        await db_session.scalar(
            select(func.count(CustomerNotification.id)).where(
                CustomerNotification.user_id == user_id
            )
        )
        or 0
    )
    assert after_7d == before_notifs + 1

    # Check at T-2d and T-12h -> 1 each
    await dropship_subscription_service.resolve_effective_plan(
        db_session, user_id, now=base_end - timedelta(days=2)
    )
    await dropship_subscription_service.resolve_effective_plan(
        db_session, user_id, now=base_end - timedelta(hours=12)
    )
    after_1d = int(
        await db_session.scalar(
            select(func.count(CustomerNotification.id)).where(
                CustomerNotification.user_id == user_id
            )
        )
        or 0
    )
    assert after_1d == before_notifs + 3

    # 3. Past expiry with balance 701 >= 499 & auto_renew=True -> Wallet Auto-Renew succeeds!
    eff_renewed = await dropship_subscription_service.resolve_effective_plan(
        db_session, user_id, now=base_end + timedelta(hours=1)
    )
    assert eff_renewed.plan.slug == "growth"
    assert eff_renewed.in_grace_period is False
    fresh_prof = await db_session.get(DropshipperProfile, profile_id)
    assert fresh_prof is not None
    assert fresh_prof.available_balance == 701 - 499  # 202

    # 4. Next expiry with balance 202 < 499 -> 3-Day Grace Period keeps Growth active!
    sub_row = await db_session.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user_id)
    )
    assert sub_row is not None and sub_row.current_period_end is not None
    next_end = sub_row.current_period_end
    eff_grace = await dropship_subscription_service.resolve_effective_plan(
        db_session, user_id, now=next_end + timedelta(days=1)
    )
    assert eff_grace.plan.slug == "growth"
    assert eff_grace.in_grace_period is True
    assert eff_grace.subscription is not None and eff_grace.subscription.status == "grace"

    # 5. Past 3-day grace -> Soft Downgrade to Starter (Free)!
    eff_expired = await dropship_subscription_service.resolve_effective_plan(
        db_session, user_id, now=next_end + timedelta(days=5)
    )
    assert eff_expired.plan.slug == "starter"
    assert eff_expired.subscription is not None and eff_expired.subscription.status == "expired"

    # Update sub timestamps to real past so HTTP endpoints see expired state
    sub_row = await db_session.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user_id)
    )
    assert sub_row is not None
    sub_row.current_period_end = datetime.now(UTC) - timedelta(days=5)
    sub_row.grace_ends_at = datetime.now(UTC) - timedelta(days=2)
    await db_session.commit()

    # On Starter: 5 external products succeed, 6th is gated with 403 plan_limit
    for i in range(5):
        r_ext = await client.post(
            "/api/v1/dropshipper/external-products",
            headers=headers,
            json={"title": f"Ext Item {i}", "price": 500, "stock": 5},
        )
        assert r_ext.status_code == 201, r_ext.text
    r_ext_6 = await client.post(
        "/api/v1/dropshipper/external-products",
        headers=headers,
        json={"title": "Ext Item 6", "price": 500, "stock": 5},
    )
    assert r_ext_6.status_code == 403
    ext_err = r_ext_6.json()["error"]
    assert ext_err["code"] == "plan_limit"
    assert ext_err["current_plan"] == "starter"
    assert ext_err["required_plan"] == "growth"
    assert ext_err["limit"] == 5
    assert ext_err["message_bn"]

    # CAPI/GTM gated on Starter with 403 plan_limit, while basic Meta Pixel stays free!
    r_capi_block = await client.patch(
        "/api/v1/dropshipper/store/seo-tracking",
        headers=headers,
        json={"gtm_id": "GTM-TEST123"},
    )
    assert r_capi_block.status_code == 403
    capi_err = r_capi_block.json()["error"]
    assert capi_err["code"] == "plan_limit"
    assert capi_err["current_plan"] == "starter"
    assert capi_err["required_plan"] == "growth"
    assert capi_err["message_bn"]
    r_pixel_free = await client.patch(
        "/api/v1/dropshipper/store/seo-tracking",
        headers=headers,
        json={"meta_pixel_id": "123456789012345"},
    )
    assert r_pixel_free.status_code == 200

    # CRITICAL: Implesia Mart dropship orders & wallet withdrawals STILL WORK on Soft Downgrade!
    r_order = await client.post(
        "/api/v1/dropshipper/orders",
        headers={**headers, "Idempotency-Key": f"soft-{uuid.uuid4().hex[:12]}"},
        json={
            "items": [{"product_id": str(imp_prod_id), "quantity": 1, "selling_price": 1500}],
            "customer_name": "Buyer",
            "phone": "01712345678",
            "district": "Dhaka",
            "address": "Banani Road 11",
        },
    )
    assert r_order.status_code == 201, r_order.text

    r_payout = await client.post(
        "/api/v1/dropshipper/payouts",
        headers=headers,
        json={"amount": 200},
    )
    assert r_payout.status_code == 201, r_payout.text


async def test_manual_bkash_plan_payment_and_admin_approval(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers: dict[str, str],
) -> None:
    await _make_partner(db_session, email="manual-pay@example.com", slug="manual-pay", balance=0)
    headers = await _login_customer(client, "manual-pay@example.com")

    plans = (await client.get("/api/v1/public/dropshipping/plans")).json()["items"]
    biz_id = next(p["id"] for p in plans if p["slug"] == "business")

    r_req = await client.post(
        "/api/v1/dropshipper/billing/manual-payment",
        headers=headers,
        json={
            "plan_id": biz_id,
            "billing_cycle": "yearly",
            "payment_method": "bkash",
            "sender_number": "01711223344",
            "transaction_id": "BKASH-TRX-998877",
        },
    )
    assert r_req.status_code == 201, r_req.text
    pay_id = r_req.json()["id"]
    assert r_req.json()["amount"] == 9990
    assert r_req.json()["status"] == "pending"

    # Admin approves -> Business plan immediately active
    r_app = await client.post(
        f"/api/v1/admin/dropshipping/plan-payments/{pay_id}/approve",
        headers=auth_headers,
        json={"admin_note": "Verified in bKash merchant app"},
    )
    assert r_app.status_code == 200, r_app.text
    assert r_app.json()["status"] == "approved"

    r_sub = await client.get("/api/v1/dropshipper/billing/subscription", headers=headers)
    assert r_sub.status_code == 200
    assert r_sub.json()["plan"]["slug"] == "business"
    assert r_sub.json()["plan"]["allow_custom_domain"] is True
