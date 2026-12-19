"""Phase 2 regression tests: simplified 3-zone checkout without district/area/email.

Verifies:
- POST /api/v1/orders/quote accepts delivery_zone without district/area/email
- POST /api/v1/orders creates orders without district/area/email, maps clean DB district defaults,
  and works with admin order detail & Steadfast recipient address formatting
- Partner storefront quote & order endpoints work without district/area/email
- Legacy anti-cheating rule stays intact when an explicit district is sent
"""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.order import Order
from app.models.product import Product
from app.models.user import User, UserRole
from app.services.courier.steadfast_service import _format_recipient_address
from tests.test_products import _create


async def _register_partner(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    phone: str,
) -> User:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": f"Phase2 Partner {phone[-4:]}",
            "phone": phone,
            "email": f"p2_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    user = (
        await db_session.execute(select(User).where(User.email == f"p2_{phone}@example.com"))
    ).scalar_one()
    user.role = UserRole.DROPSHIPPER.value
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def test_main_checkout_quote_and_order_without_district_area_email(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    created = await _create(client, auth_headers, title="Phase2 Simple Checkout Kettle")
    product_id = str(created["id"])

    # 1. Quote each of the 3 zones without district/area/email
    expected_zones = [
        ("inside", "Inside Dhaka"),
        ("suburban", "Dhaka Suburban"),
        ("outside", "Outside Dhaka"),
    ]
    for zone, _label in expected_zones:
        q_res = await client.post(
            "/api/v1/orders/quote",
            json={
                "source": "direct",
                "delivery_zone": zone,
                "items": [{"product_id": product_id, "quantity": 1}],
            },
        )
        assert q_res.status_code == 200, q_res.text
        q_data = q_res.json()
        assert q_data["delivery_zone"] == zone
        assert q_data["delivery_available"] is True

    # 2. Create order with only 4 fields + delivery_zone (no district, area, email)
    o_res = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": f"p2-main-{uuid.uuid4()}"},
        json={
            "source": "direct",
            "delivery_zone": "suburban",
            "items": [{"product_id": product_id, "quantity": 1}],
            "customer_name": "Rakib Hasan",
            "phone": "01718000001",
            "address": "House 12, Road 5, Savar Bazar",
            "notes": "Call before arrival",
        },
    )
    assert o_res.status_code == 201, o_res.text
    order_data = o_res.json()
    assert order_data["delivery_zone"] == "suburban"
    assert order_data["district"] == "Dhaka Suburban"
    assert order_data["area"] == ""
    assert order_data["email"] == ""

    # 3. Verify admin order detail and Steadfast address formatting work cleanly
    order_id = order_data["id"]
    admin_res = await client.get(f"/api/v1/admin/orders/{order_id}", headers=auth_headers)
    assert admin_res.status_code == 200, admin_res.text
    assert admin_res.json()["district"] == "Dhaka Suburban"

    db_order = await db_session.get(Order, uuid.UUID(order_id))
    assert db_order is not None
    sf_addr = _format_recipient_address(db_order)
    assert "House 12, Road 5, Savar Bazar" in sf_addr
    assert "Dhaka Suburban" in sf_addr
    assert "Dhaka Suburban, Dhaka Suburban" not in sf_addr

    # 4. Legacy backward-compat: explicit outside district cannot claim inside zone
    legacy_q = await client.post(
        "/api/v1/orders/quote",
        json={
            "source": "direct",
            "district": "Chattogram",
            "delivery_zone": "inside",
            "items": [{"product_id": product_id, "quantity": 1}],
        },
    )
    assert legacy_q.status_code == 200, legacy_q.text
    assert legacy_q.json()["delivery_zone"] == "outside"


async def test_partner_storefront_checkout_without_district_area_email(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    created = await _create(client, auth_headers, title="Phase2 Storefront Heater")
    product_id = uuid.UUID(str(created["id"]))
    prod = await db_session.get(Product, product_id)
    assert prod is not None
    prod.published = True
    prod.allow_dropshipping = True
    prod.dropship_price = 1000
    await db_session.flush()

    partner = await _register_partner(client, db_session, phone="01718000002")
    profile = DropshipperProfile(
        user_id=partner.id,
        shop_name="Phase2 Partner Shop",
        shop_slug="phase2-partner-shop",
        shop_phone="01718000002",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug="phase2-partner-shop",
        is_published=True,
        brand_config={"shop_name": "Phase2 Partner Shop", "phone": "01718000002"},
    )
    db_session.add(store)
    await db_session.flush()

    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=product_id,
            selling_price=1600,
            is_active=True,
        )
    )
    await db_session.commit()

    q_res = await client.post(
        "/api/v1/public/stores/phase2-partner-shop/orders/quote",
        json={
            "delivery_zone": "suburban",
            "items": [
                {
                    "source_type": "implesia",
                    "product_id": str(product_id),
                    "quantity": 1,
                }
            ],
        },
    )
    assert q_res.status_code == 200, q_res.text
    assert q_res.json()["delivery_zone"] == "suburban"

    o_res = await client.post(
        "/api/v1/public/stores/phase2-partner-shop/orders",
        headers={"Idempotency-Key": f"p2-store-{uuid.uuid4()}"},
        json={
            "delivery_zone": "suburban",
            "items": [
                {
                    "source_type": "implesia",
                    "product_id": str(product_id),
                    "quantity": 1,
                }
            ],
            "customer_name": "Nusrat Jahan",
            "phone": "01718000003",
            "address": "House 9, Gazipur Chowrasta",
            "note": "Evening delivery",
        },
    )
    assert o_res.status_code == 201, o_res.text
    order_number = o_res.json()["order_number"]
    saved = (
        await db_session.execute(select(Order).where(Order.number == order_number))
    ).scalar_one()
    assert saved.delivery_zone == "suburban"
    assert saved.district == "Dhaka Suburban"
    assert saved.area == ""
