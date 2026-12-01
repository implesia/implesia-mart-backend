"""Phase 38 tests: external products, mixed-cart split, send-to-implesia, incomplete & ad spend."""

from __future__ import annotations

import uuid
from datetime import date

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshippingSettings,
    PayoutMethod,
)
from app.models.order import Order, OrderOrigin, OrderSource, OrderStatus
from app.models.product import Product, StockStatus
from app.models.user import User
from app.schemas.user import UserCreate
from app.services import user_service
from tests.conftest import TEST_PASSWORD


async def _login_customer(client: AsyncClient, email: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _setup_approved_partner(
    db: AsyncSession,
    *,
    email: str,
    slug: str,
    auto_forward: bool = False,
) -> tuple[User, DropshipperProfile]:
    settings_row = await db.get(DropshippingSettings, 1)
    if settings_row is None:
        settings_row = DropshippingSettings(id=1, enabled=True)
        db.add(settings_row)
    else:
        settings_row.enabled = True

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
        shop_phone="01711000001",
        payout_method=PayoutMethod.BKASH.value,
        payout_account_number="01711000001",
        auto_forward_orders=auto_forward,
    )
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return user, profile


async def _create_implesia_dropship_product(db: AsyncSession, slug: str) -> Product:
    prod = Product(
        slug=slug,
        title=f"Implesia Watch {slug}",
        subtitle="Original gadget",
        price=1500,
        cost_price=700,
        quantity=20,
        status=StockStatus.AVAILABLE.value,
        published=True,
        allow_dropshipping=True,
        dropship_price=1000,
        min_sell_price=1100,
        max_sell_price=2500,
        weight_grams=400,
        content={},
    )
    db.add(prod)
    await db.commit()
    await db.refresh(prod)
    return prod


async def test_phase38_hybrid_saas_end_to_end(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers: dict[str, str],
) -> None:
    partner_a, profile_a = await _setup_approved_partner(
        db_session, email="hybrid-a@example.com", slug="hybrid-a", auto_forward=False
    )
    partner_a_id = partner_a.id
    profile_a_id = profile_a.id
    _partner_b, _profile_b = await _setup_approved_partner(
        db_session, email="hybrid-b@example.com", slug="hybrid-b", auto_forward=False
    )
    headers_a = await _login_customer(client, "hybrid-a@example.com", TEST_PASSWORD)
    headers_b = await _login_customer(client, "hybrid-b@example.com", TEST_PASSWORD)

    imp_prod = await _create_implesia_dropship_product(db_session, "imp-watch-38")

    # Provision Growth plan for partner_a so incomplete-checkout recovery is enabled
    r_plans = await client.get("/api/v1/public/dropshipping/plans")
    assert r_plans.status_code == 200
    growth_plan_id = next(p["id"] for p in r_plans.json()["items"] if p["slug"] == "growth")
    profile_a.available_balance = 1000
    await db_session.commit()
    r_sub = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers=headers_a,
        json={"plan_id": growth_plan_id, "billing_cycle": "monthly"},
    )
    assert r_sub.status_code == 200, r_sub.text

    # 1. Provision store + save CMS (navbar/footer/pages) + publish
    r_store = await client.get("/api/v1/dropshipper/store", headers=headers_a)
    assert r_store.status_code == 200
    store_slug = r_store.json()["slug"]

    r_cms = await client.patch(
        "/api/v1/dropshipper/store",
        headers=headers_a,
        json={
            "navbar_config": {"links": [{"label": "Shop", "href": "#all-products"}]},
            "footer_config": {"copyright": "Hybrid A"},
            "pages_config": {"about": "About Hybrid A", "faq": "FAQ text"},
        },
    )
    assert r_cms.status_code == 200
    assert r_cms.json()["pages_config"]["about"] == "About Hybrid A"

    # Import Implesia product, then publish store
    r_imp = await client.post(
        "/api/v1/dropshipper/store/products",
        headers=headers_a,
        json={"items": [{"product_id": str(imp_prod.id), "selling_price": 1600}]},
    )
    assert r_imp.status_code == 201

    r_pub = await client.post("/api/v1/dropshipper/store/publish", headers=headers_a)
    assert r_pub.status_code == 200, r_pub.text

    # 2. Create External Product + verify tenant isolation
    r_ext = await client.post(
        "/api/v1/dropshipper/external-products",
        headers=headers_a,
        json={
            "title": "Custom Leather Strap",
            "price": 600,
            "cost_price": 250,
            "stock": 5,
            "weight_grams": 150,
            "is_featured": True,
            "is_active": True,
        },
    )
    assert r_ext.status_code == 201, r_ext.text
    ext_id = r_ext.json()["id"]

    # Partner B cannot edit Partner A's external product
    r_iso = await client.patch(
        f"/api/v1/dropshipper/external-products/{ext_id}",
        headers=headers_b,
        json={"price": 100},
    )
    assert r_iso.status_code == 404

    # Public storefront returns BOTH Implesia and External products + CMS
    r_pub_store = await client.get(f"/api/v1/public/stores/{store_slug}")
    assert r_pub_store.status_code == 200
    assert r_pub_store.json()["pages_config"]["about"] == "About Hybrid A"

    r_pub_prods = await client.get(f"/api/v1/public/stores/{store_slug}/products")
    assert r_pub_prods.status_code == 200
    sources = {p["source_type"] for p in r_pub_prods.json()["items"]}
    assert sources == {"implesia", "external"}

    # 3. Capture incomplete checkout (24h upsert)
    r_inc1 = await client.post(
        f"/api/v1/public/stores/{store_slug}/incomplete-checkout",
        json={
            "customer_name": "Rahim",
            "phone": "01712345678",
            "district": "Dhaka",
            "estimated_total": 2200,
        },
    )
    assert r_inc1.status_code == 202
    r_inc2 = await client.post(
        f"/api/v1/public/stores/{store_slug}/incomplete-checkout",
        json={
            "customer_name": "Rahim Updated",
            "phone": "01712345678",
            "district": "Dhaka",
            "estimated_total": 2270,
        },
    )
    assert r_inc2.status_code == 202
    assert r_inc1.json()["id"] == r_inc2.json()["id"]

    # 4. Mixed-Cart Public Order -> Splits into 2 sub-orders (implesia vs partner)
    r_mix = await client.post(
        f"/api/v1/public/stores/{store_slug}/orders",
        headers={"Idempotency-Key": f"mix-{uuid.uuid4().hex[:12]}"},
        json={
            "items": [
                {"source_type": "implesia", "product_id": str(imp_prod.id), "quantity": 1},
                {"source_type": "external", "product_id": ext_id, "quantity": 2},
            ],
            "customer_name": "Rahim",
            "phone": "01712345678",
            "district": "Dhaka",
            "address": "House 12, Banani",
        },
    )
    assert r_mix.status_code == 201, r_mix.text
    mix_data = r_mix.json()
    assert len(mix_data["sub_order_numbers"]) == 2
    imp_order_num, ext_order_num = mix_data["sub_order_numbers"]

    # Incomplete order auto-marked converted!
    r_inc_list = await client.get("/api/v1/dropshipper/incomplete-orders", headers=headers_a)
    assert r_inc_list.status_code == 200
    assert r_inc_list.json()["items"][0]["status"] == "converted"
    assert r_inc_list.json()["items"][0]["converted_order_number"] == imp_order_num

    # Check Implesia order is pending_partner (since auto_forward=False)
    imp_row = await db_session.scalar(select(Order).where(Order.number == imp_order_num))
    ext_row = await db_session.scalar(select(Order).where(Order.number == ext_order_num))
    assert imp_row is not None and ext_row is not None
    assert imp_row.fulfillment_owner == "implesia"
    assert imp_row.partner_fulfillment_status == "pending_partner"
    assert ext_row.fulfillment_owner == "partner"
    assert ext_row.partner_fulfillment_status == "self_fulfilled"

    # Retail order in ready-to-pack stays visible; pending_partner dropship order is excluded
    retail_order = Order(
        number=f"RET-{uuid.uuid4().hex[:8].upper()}",
        origin=OrderOrigin.ONLINE.value,
        source=OrderSource.DIRECT.value,
        status=OrderStatus.CONFIRMED.value,
        customer_name="Retail Buyer",
        phone="01811111111",
        district="Dhaka",
        area="Dhanmondi",
        delivery_zone="inside",
        address="Dhanmondi",
        subtotal=500,
        shipping=70,
        total=570,
        payment_method="cod",
    )
    db_session.add(retail_order)
    imp_row.status = OrderStatus.CONFIRMED.value
    await db_session.commit()

    r_rtp1 = await client.get("/api/v1/admin/orders/ready-to-pack", headers=auth_headers)
    assert r_rtp1.status_code == 200
    rtp_nums1 = {o["number"] for o in r_rtp1.json()["items"]}
    assert retail_order.number in rtp_nums1
    assert imp_order_num not in rtp_nums1

    # 5. 1-Click Send to Implesia -> Now appears in ready-to-pack!
    r_send = await client.post(
        f"/api/v1/dropshipper/orders/{imp_order_num}/send-to-implesia",
        headers=headers_a,
    )
    assert r_send.status_code == 200, r_send.text
    assert r_send.json()["partner_fulfillment_status"] == "sent_to_implesia"

    r_rtp2 = await client.get("/api/v1/admin/orders/ready-to-pack", headers=auth_headers)
    rtp_nums2 = {o["number"] for o in r_rtp2.json()["items"]}
    assert imp_order_num in rtp_nums2

    # 6. Self-fulfilled status update on external order works; blocked on Implesia order
    r_self_ok = await client.patch(
        f"/api/v1/dropshipper/orders/{ext_order_num}/self-status",
        headers=headers_a,
        json={"status": "delivered", "note": "Handed over by local rider"},
    )
    assert r_self_ok.status_code == 200
    assert r_self_ok.json()["status"] == "delivered"

    r_self_block = await client.patch(
        f"/api/v1/dropshipper/orders/{imp_order_num}/self-status",
        headers=headers_a,
        json={"status": "delivered"},
    )
    assert r_self_block.status_code == 422

    # 7. Offline External Order
    r_off = await client.post(
        "/api/v1/dropshipper/orders/offline",
        headers={**headers_a, "Idempotency-Key": f"off-{uuid.uuid4().hex[:12]}"},
        json={
            "items": [{"source_type": "external", "product_id": ext_id, "quantity": 1}],
            "customer_name": "Phone Buyer",
            "phone": "01911223344",
            "district": "Dhaka",
            "address": "Uttara Sector 7",
        },
    )
    assert r_off.status_code == 201
    assert r_off.json()["fulfillment_owner"] == "partner"

    # 8. Ad Spend & True Net Profit Analytics
    r_ad = await client.post(
        "/api/v1/dropshipper/analytics/ad-spend",
        headers=headers_a,
        json={
            "spend_date": date.today().isoformat(),
            "platform": "meta",
            "amount_bdt": 300,
            "note": "Boosted watch reel",
        },
    )
    assert r_ad.status_code == 201

    r_an = await client.get("/api/v1/dropshipper/analytics/overview", headers=headers_a)
    assert r_an.status_code == 200
    an = r_an.json()
    # Delivered external order profit = (600 - 250) * 2 = 700; ad_spend = 300; net = 400
    assert an["gross_profit_bdt"] == 700
    assert an["ad_spend_bdt"] == 300
    assert an["net_profit_bdt"] == 400
    assert an["implesia_orders_count"] == 1
    assert an["external_orders_count"] == 2

    # 9. Admin 360 Partner Overview
    r_360 = await client.get(
        f"/api/v1/admin/dropshipping/partners/{profile_a_id}/overview",
        headers=auth_headers,
    )
    assert r_360.status_code == 200, r_360.text
    ov = r_360.json()
    assert ov["store_slug"] == store_slug
    assert ov["store_published"] is True
    assert ov["implesia_orders_count"] == 1
    assert ov["external_orders_count"] == 2
    assert ov["wholesale_revenue_generated_bdt"] == 1000
    assert len(ov["top_products"]) >= 1
    assert partner_a_id == uuid.UUID(ov["user_id"])
