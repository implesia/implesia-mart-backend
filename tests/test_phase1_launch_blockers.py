"""Targeted regression tests for Phase 1 launch blockers and core admin/order/validation fixes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.order import Order, OrderStatus
from app.models.user import User
from app.services import notification_service, order_admin_service
from tests.test_coupons import ADMIN as ADMIN_COUPONS
from tests.test_coupons import _coupon, _place
from tests.test_orders import _move
from tests.test_products import _create


async def test_stock_history_includes_actor_name(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    product = await _create(client, auth_headers, price=500, quantity=5, title="Stock Actor Item")
    adj = await client.post(
        "/api/v1/admin/inventory/adjustments",
        headers=auth_headers,
        json={"product_id": product["id"], "quantity": 3, "reason": "Restock check"},
    )
    assert adj.status_code == 201, adj.text
    res = await client.get(
        "/api/v1/admin/inventory/movements",
        params={"product_id": product["id"]},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    items = res.json()["items"]
    assert len(items) >= 1
    assert items[0]["actor_id"] is not None
    assert items[0]["actor_name"]
    assert items[0]["actor_name"] != items[0]["actor_id"]


async def test_admin_coupon_delete_past_expiry_min_zero_and_negative_discount(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    now = datetime.now(UTC)

    # 1. Negative discount returns clear validation copy
    neg = await client.post(
        ADMIN_COUPONS,
        headers=auth_headers,
        json={"code": "NEG10", "discount_type": "fixed", "value": -50},
    )
    assert neg.status_code == 422, neg.text
    assert "negative" in neg.text.lower()

    # 2. Past expiry date rejected on create
    past = await client.post(
        ADMIN_COUPONS,
        headers=auth_headers,
        json={
            "code": "PAST10",
            "discount_type": "percent",
            "value": 10,
            "ends_at": (now - timedelta(hours=2)).isoformat(),
        },
    )
    assert past.status_code == 422, past.text
    assert "future" in past.text.lower()

    # 3. Default min_order_amount=0 succeeds and normalizes to None
    created = await client.post(
        ADMIN_COUPONS,
        headers=auth_headers,
        json={
            "code": "MINZERO10",
            "discount_type": "percent",
            "value": 10,
            "min_order_amount": 0,
            "ends_at": (now + timedelta(days=3)).isoformat(),
        },
    )
    assert created.status_code == 201, created.text
    coupon = created.json()
    assert coupon["min_order_amount"] is None

    # 4. Past expiry date rejected on update
    patch_past = await client.patch(
        f"{ADMIN_COUPONS}/{coupon['id']}",
        headers=auth_headers,
        json={"ends_at": (now - timedelta(minutes=30)).isoformat()},
    )
    assert patch_past.status_code == 422, patch_past.text
    assert "future" in patch_past.text.lower()

    # 5. Delete unused coupon succeeds (204)
    deleted = await client.delete(f"{ADMIN_COUPONS}/{coupon['id']}", headers=auth_headers)
    assert deleted.status_code == 204, deleted.text
    missing = await client.get(f"{ADMIN_COUPONS}/{coupon['id']}", headers=auth_headers)
    assert missing.status_code == 404

    # 6. Delete redeemed coupon returns 409 Conflict instead of 500
    product = await _create(
        client, auth_headers, price=1000, quantity=5, title="Coupon Delete Item"
    )
    redeemed_coupon = await _coupon(client, auth_headers, code="USED10")
    order_res = await _place(client, product["id"], coupon_code="USED10")
    assert order_res.status_code == 201, order_res.text
    del_used = await client.delete(
        f"{ADMIN_COUPONS}/{redeemed_coupon['id']}", headers=auth_headers
    )
    assert del_used.status_code == 409, del_used.text


async def test_dropshipper_apply_requires_nid_and_preserves_referred_by_code(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Seed an approved referrer with a known referral_code
    ref_reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Referrer Partner",
            "phone": "01755110001",
            "email": "referrer.p1@example.com",
            "password": "Password123!",
        },
    )
    assert ref_reg.status_code == 201, ref_reg.text
    ref_user = await db_session.scalar(select(User).where(User.phone == "01755110001"))
    assert ref_user is not None
    ref_profile = DropshipperProfile(
        user_id=ref_user.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug="ref-p1-shop",
        shop_name="Ref P1 Shop",
        shop_phone="01755110001",
        nid_number="1234567890",
        nid_number_normalized="1234567890",
        nid_front_key="kyc/ref/front.jpg",
        nid_back_key="kyc/ref/back.jpg",
        payout_method="bkash",
        payout_account_number="01755110001",
        payout_account_name="Referrer Partner",
        referral_code="REF-P1-KEEP",
    )
    db_session.add(ref_profile)
    await db_session.commit()

    # Register applicant
    app_reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Applicant P1",
            "phone": "01755110002",
            "email": "applicant.p1@example.com",
            "password": "Password123!",
        },
    )
    assert app_reg.status_code == 201, app_reg.text
    app_headers = {"Authorization": f"Bearer {app_reg.json()['access_token']}"}
    app_user = await db_session.scalar(select(User).where(User.phone == "01755110002"))
    assert app_user is not None

    base = {
        "shop_name": "Applicant P1 Store",
        "shop_phone": "01755110002",
        "payout_method": "bkash",
        "payout_account_number": "01755110002",
        "payout_account_name": "Applicant P1",
        "policy_accepted": True,
        "referral_code": "REF-P1-KEEP",
    }

    # Missing NID number -> 422
    no_nid = await client.post("/api/v1/dropshipper/apply", headers=app_headers, json=base)
    assert no_nid.status_code == 422, no_nid.text
    assert no_nid.json()["error"]["code"] == "nid_number_required"

    # NID number provided but missing NID photos -> 422
    no_photos = await client.post(
        "/api/v1/dropshipper/apply",
        headers=app_headers,
        json={**base, "nid_number": "9876543210"},
    )
    assert no_photos.status_code == 422, no_photos.text
    assert no_photos.json()["error"]["code"] == "nid_photos_required"

    # Valid NID + front/back tokens -> 201 and returns referred_by_code
    from tests.test_site_footer import JPEG

    up_front = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=app_headers,
        data={"field": "nid_front"},
        files={"file": ("front.jpg", JPEG, "image/jpeg")},
    )
    assert up_front.status_code == 200, up_front.text
    up_back = await client.post(
        "/api/v1/dropshipper/profile/upload",
        headers=app_headers,
        data={"field": "nid_back"},
        files={"file": ("back.jpg", JPEG, "image/jpeg")},
    )
    assert up_back.status_code == 200, up_back.text
    ok = await client.post(
        "/api/v1/dropshipper/apply",
        headers=app_headers,
        json={
            **base,
            "nid_number": "9876543210",
            "nid_front_token": up_front.json()["upload_token"],
            "nid_back_token": up_back.json()["upload_token"],
        },
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["referred_by_code"] == "REF-P1-KEEP"

    # Admin rejects -> /me still returns referred_by_code so FE preserves it on re-apply
    profile_id = ok.json()["id"]
    reject = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/reject",
        headers=auth_headers,
        json={"reason": "Fix logo"},
    )
    assert reject.status_code == 200, reject.text
    me = await client.get("/api/v1/dropshipper/me", headers=app_headers)
    assert me.status_code == 200, me.text
    assert me.json()["profile"]["referred_by_code"] == "REF-P1-KEEP"


async def test_cod_delivered_marks_paid_customer_email_stored_and_clean_shipped_notif(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Register logged-in customer with email
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Buyer Email",
            "phone": "01755220001",
            "email": "buyer.email@example.com",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201, reg.text
    cust_headers = {
        "Authorization": f"Bearer {reg.json()['access_token']}",
        "Idempotency-Key": f"cod-p1-{uuid.uuid4()}",
    }
    product = await _create(client, auth_headers, price=800, quantity=5, title="COD Order Item")

    # Place COD order with empty email payload -> backend stores customer's account email
    placed = await client.post(
        "/api/v1/orders",
        headers=cust_headers,
        json={
            "source": "direct",
            "customer_name": "Buyer Email",
            "phone": "01755220001",
            "email": "",
            "district": "",
            "area": "Dhanmondi",
            "address": "House 10, Dhanmondi",
            "delivery_zone": "inside",
            "payment_method": "cod",
            "items": [{"product_id": product["id"], "quantity": 1}],
        },
    )
    assert placed.status_code == 201, placed.text
    order_id = placed.json()["id"]

    order_row = await db_session.get(Order, uuid.UUID(order_id))
    assert order_row is not None
    assert order_row.email == "buyer.email@example.com"
    assert order_admin_service.full_address_of(order_row) == "House 10, Dhanmondi"

    # Transition COD order: new -> confirmed -> packed -> shipped -> delivered
    for step in ("confirmed", "packed", "shipped"):
        res = await _move(client, auth_headers, order_id, step)
        assert res.status_code == 200, res.text

    # Shipped notification should NOT contain raw placeholder strings
    notif_en = await notification_service.create_order_status_notification(
        db_session, order_row, "shipped", language="en"
    )
    assert notif_en is not None
    assert "TBD" not in notif_en.message
    assert "N/A" not in notif_en.message

    notif_bn = await notification_service.create_order_status_notification(
        db_session, order_row, "shipped", language="bn"
    )
    assert notif_bn is not None
    assert "নির্ধারিত হয়নি" not in notif_bn.message
    assert "প্রযোজ্য নয়" not in notif_bn.message

    # Mark delivered -> COD payment is automatically marked Paid (due_amount == 0)
    delivered = await _move(client, auth_headers, order_id, "delivered")
    assert delivered.status_code == 200, delivered.text
    body = delivered.json()
    assert body["status"] == OrderStatus.DELIVERED.value
    assert body["payment_status"] == "paid"
    assert body["paid_amount"] == body["total"]
    assert body["due_amount"] == 0


async def test_supplier_phone_and_blank_name_validation(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    bad_phone = await client.post(
        "/api/v1/admin/inventory/suppliers",
        headers=auth_headers,
        json={"name": "Bad Phone Supplier", "phone": "abc123"},
    )
    assert bad_phone.status_code == 422, bad_phone.text

    blank_name = await client.post(
        "/api/v1/admin/inventory/suppliers",
        headers=auth_headers,
        json={"name": "   ", "phone": "01712345678"},
    )
    assert blank_name.status_code == 422, blank_name.text

    good = await client.post(
        "/api/v1/admin/inventory/suppliers",
        headers=auth_headers,
        json={"name": "Valid Supplier", "phone": "+880 1712-345678"},
    )
    assert good.status_code == 201, good.text
    assert good.json()["phone"] == "+880 1712-345678"
