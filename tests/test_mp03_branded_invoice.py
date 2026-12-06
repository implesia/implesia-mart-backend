"""Phase 3 (F3A) tests: partner-branded invoice & packing slip print data + access control."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, PayoutMethod
from app.models.order import Order, OrderItem, OrderStatus
from app.models.user import User, UserRole


async def _auth(client: AsyncClient, email: str, *, staff: bool) -> dict[str, str]:
    url = "/api/v1/auth/login" if staff else "/api/v1/customer/auth/login"
    body = (
        {"email": email, "password": "Pass1234!"}
        if staff
        else {"identifier": email, "password": "Pass1234!"}
    )
    r = await client.post(url, json=body)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.mark.asyncio
async def test_partner_branded_print_data_isolation_and_bulk_50(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin = User(
        email="mp03_admin@implesia.com",
        password_hash=hash_password("Pass1234!"),
        full_name="MP03 Admin",
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    partner_a = User(
        email="mp03_partner_a@implesia.com",
        password_hash=hash_password("Pass1234!"),
        full_name="Partner A",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    partner_b = User(
        email="mp03_partner_b@implesia.com",
        password_hash=hash_password("Pass1234!"),
        full_name="Partner B",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add_all([admin, partner_a, partner_b])
    await db_session.flush()

    prof_a = DropshipperProfile(
        user_id=partner_a.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug="alpha-gadgets-mp03",
        shop_name="Alpha Gadgets BD",
        shop_phone="01755667788",
        shop_address="House 12, Dhanmondi, Dhaka",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01755667788",
        payout_account_name="Partner A",
    )
    prof_b = DropshipperProfile(
        user_id=partner_b.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug="beta-shop-mp03",
        shop_name="Beta Shop",
        shop_phone="01811223344",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01811223344",
        payout_account_name="Partner B",
    )
    db_session.add_all([prof_a, prof_b])
    await db_session.flush()
    store_a = DropshipperStore(
        dropshipper_id=partner_a.id,
        profile_id=prof_a.id,
        slug="alpha-gadgets-mp03",
        is_published=True,
    )
    db_session.add(store_a)

    # Retail order
    retail_order = Order(
        number=f"IM-{uuid.uuid4().hex[:8].upper()}",
        customer_name="Retail Buyer",
        phone="01911001100",
        district="Dhaka",
        area="Banani",
        address="Road 11",
        delivery_zone="inside",
        source="direct",
        channel="web",
        origin="online",
        status=OrderStatus.CONFIRMED.value,
        subtotal=1500,
        shipping=60,
        total=1560,
        due_amount=1560,
    )
    retail_order.items.append(
        OrderItem(
            title="Retail Earbuds",
            slug="retail-earbuds",
            unit_price=1500,
            quantity=1,
            line_total=1500,
        )
    )

    # Partner B order (must NOT be accessible to Partner A)
    partner_b_order = Order(
        number=f"IM-{uuid.uuid4().hex[:8].upper()}",
        customer_name="Secret Partner B Buyer",
        phone="01822002200",
        district="Dhaka",
        area="Uttara",
        address="Sector 7",
        delivery_zone="inside",
        source="direct",
        channel="dropship",
        origin="online",
        dropshipper_id=partner_b.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="sent_to_implesia",
        white_label_shop_name="Beta Shop",
        status=OrderStatus.CONFIRMED.value,
        subtotal=900,
        shipping=60,
        total=960,
        due_amount=960,
    )

    # 50 bulk orders for Partner A (tests bulk print of 50 orders + Bangla text + zero delivery)
    partner_a_ids: list[str] = []
    db_session.add_all([retail_order, partner_b_order])
    for i in range(50):
        o = Order(
            number=f"IM-{uuid.uuid4().hex[:8].upper()}",
            customer_name=f"গ্রাহক {i + 1}",
            phone="01712345678",
            district="Dhaka",
            area="Mirpur",
            address=f"বাসা {i + 1}, রোড ৫, মিরপুর ১০, ঢাকা",
            delivery_zone="inside",
            source="direct",
            channel="dropship",
            origin="online",
            dropshipper_id=partner_a.id,
            fulfillment_owner="implesia",
            partner_fulfillment_status="sent_to_implesia",
            white_label_shop_name="Alpha Gadgets BD",
            white_label_shop_phone="01755667788",
            status=OrderStatus.CONFIRMED.value,
            subtotal=1200,
            shipping=0 if i == 0 else 70,
            total=1200 if i == 0 else 1270,
            due_amount=1200 if i == 0 else 1270,
            dropship_wholesale_total=700,
            dropship_profit_amount=500,
        )
        o.items.append(
            OrderItem(
                title="ওয়্যারলেস স্মার্টওয়াচ প্রো ম্যাক্স আল্ট্রা বাংলা টেক্সট টেস্ট",
                slug="smartwatch-pro",
                unit_price=1200,
                quantity=1,
                line_total=1200,
            )
        )
        db_session.add(o)
        await db_session.flush()
        partner_a_ids.append(str(o.id))

    await db_session.commit()
    retail_id = str(retail_order.id)
    partner_b_id = str(partner_b_order.id)

    admin_hdrs = await _auth(client, admin.email, staff=True)
    partner_a_hdrs = await _auth(client, partner_a.email, staff=False)

    # 1. Partner A bulk-prints 50 own orders + tries to sneak in Partner B & Retail order IDs
    r_pa = await client.post(
        "/api/v1/dropshipper/orders/print-data",
        json={"ids": [*partner_a_ids, partner_b_id, retail_id]},
        headers=partner_a_hdrs,
    )
    assert r_pa.status_code == 200, r_pa.text
    pa_body = r_pa.json()
    assert len(pa_body["orders"]) == 50
    assert set(pa_body["missing"]) == {partner_b_id, retail_id}
    first = pa_body["orders"][0]
    assert first["white_label_shop_name"] == "Alpha Gadgets BD"
    assert first["white_label_shop_phone"] == "01755667788"
    assert first["white_label_shop_address"] == "House 12, Dhanmondi, Dhaka"
    assert first["tracking_page_url"].startswith("/s/alpha-gadgets-mp03/order-status?number=")
    # Zero internal wholesale/cost/profit fields in print payload
    assert "dropship_wholesale_total" not in first
    assert "dropship_profit_amount" not in first
    assert "unit_cost" not in first["items"][0]

    # 2. Admin print-data returns retail order as Implesia AND dropship order as partner-branded
    r_adm = await client.post(
        "/api/v1/admin/orders/print-data",
        json={"ids": [retail_id, partner_a_ids[0]]},
        headers=admin_hdrs,
    )
    assert r_adm.status_code == 200, r_adm.text
    adm_orders = {o["id"]: o for o in r_adm.json()["orders"]}
    assert adm_orders[retail_id]["dropshipper_id"] is None
    assert adm_orders[retail_id]["white_label_shop_name"] is None
    assert adm_orders[partner_a_ids[0]]["white_label_shop_name"] == "Alpha Gadgets BD"
