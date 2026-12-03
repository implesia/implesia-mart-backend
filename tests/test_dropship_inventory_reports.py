"""Tests for Dropship Demand vs Stock Reports, Held Stock, Catalog Excel Import/Undo & OOS guard."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO

import pytest
from httpx import AsyncClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshippingSettings
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderItem, OrderOrigin, OrderStatus
from app.models.product import Product
from app.models.user import User, UserRole
from app.services import dropship_inventory_report_service as inv_service


async def _login_admin(client: AsyncClient, admin: User) -> dict[str, str]:
    res = await client.post(
        "/api/v1/auth/login", json={"email": admin.email, "password": "Pass1234!"}
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _make_xlsx(headers: list[str], rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_demand_vs_stock_partner_products_held_orders_and_exports(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    suffix = uuid.uuid4().hex[:5]
    now = datetime.now(UTC)

    admin = User(
        email=f"inv-admin-{suffix}@implesia.com",
        full_name="Inventory Admin",
        role=UserRole.SUPERADMIN.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    partner = User(
        email=f"inv-p-{suffix}@implesia.com",
        phone=f"01755{suffix}",
        full_name="Partner Inv",
        role=UserRole.DROPSHIPPER.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    db_session.add_all([admin, partner])
    await db_session.flush()

    prof = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        tier="trusted",
        shop_slug=f"inv-shop-{suffix}",
        shop_name=f"Inv Shop {suffix}",
        shop_phone="01812345678",
        payout_method="bkash",
        payout_account_number="01812345678",
        payout_account_name="Partner Inv",
    )
    db_session.add(prof)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=prof.id,
        slug=f"inv-store-{suffix}",
        is_published=True,
        published_at=now,
        brand_config={"shop_name": prof.shop_name, "phone": "01812345678"},
    )
    db_session.add(store)
    await db_session.flush()

    prod = Product(
        slug=f"fast-charger-{suffix}",
        title="Fast Charger 65W",
        category="gadget",
        status="available",
        price=1500,
        cost_price=Decimal("700.00"),
        dropship_price=1000,
        min_sell_price=1200,
        max_sell_price=2000,
        allow_dropshipping=True,
        quantity=10,
        published=True,
        content={},
    )
    db_session.add(prod)
    await db_session.flush()

    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id, product_id=prod.id, selling_price=1500, is_active=True
        )
    )

    # Order 1: Awaiting partner (holding 4 units of stock!)
    o_wait = Order(
        number=f"IM-IW-{suffix.upper()}1",
        source="cart",
        origin=OrderOrigin.ONLINE.value,
        status=OrderStatus.NEW.value,
        inventory_held=True,
        dropshipper_id=partner.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="pending_partner",
        customer_name="Cust Wait",
        phone="01711111111",
        district="Dhaka",
        area="Mirpur",
        address="R1",
        delivery_zone="inside",
        subtotal=6000,
        shipping=60,
        total=6060,
        created_at=now,
    )
    # Order 2: Delivered (10 units -> high velocity!)
    o_deliv = Order(
        number=f"IM-ID-{suffix.upper()}2",
        source="cart",
        origin=OrderOrigin.ONLINE.value,
        status=OrderStatus.DELIVERED.value,
        inventory_held=False,
        dropshipper_id=partner.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="sent_to_implesia",
        customer_name="Cust Deliv",
        phone="01722222222",
        district="Dhaka",
        area="Uttara",
        address="R2",
        delivery_zone="inside",
        subtotal=15000,
        shipping=60,
        total=15060,
        created_at=now,
    )
    # Order 3: Returned / RTO (2 units)
    o_rto = Order(
        number=f"IM-IR-{suffix.upper()}3",
        source="cart",
        origin=OrderOrigin.ONLINE.value,
        status=OrderStatus.RETURNED.value,
        inventory_held=False,
        dropshipper_id=partner.id,
        fulfillment_owner="implesia",
        partner_fulfillment_status="sent_to_implesia",
        customer_name="Cust RTO",
        phone="01733333333",
        district="Dhaka",
        area="Banani",
        address="R3",
        delivery_zone="inside",
        subtotal=3000,
        shipping=60,
        total=3060,
        created_at=now,
    )
    db_session.add_all([o_wait, o_deliv, o_rto])
    await db_session.flush()

    db_session.add_all(
        [
            OrderItem(
                order_id=o_wait.id,
                product_id=prod.id,
                title=prod.title,
                slug=prod.slug,
                sku=prod.slug,
                unit_price=1500,
                quantity=4,
                line_total=6000,
            ),
            OrderItem(
                order_id=o_deliv.id,
                product_id=prod.id,
                title=prod.title,
                slug=prod.slug,
                sku=prod.slug,
                unit_price=1500,
                quantity=10,
                line_total=15000,
            ),
            OrderItem(
                order_id=o_rto.id,
                product_id=prod.id,
                title=prod.title,
                slug=prod.slug,
                sku=prod.slug,
                unit_price=1500,
                quantity=2,
                line_total=3000,
            ),
        ]
    )
    await db_session.commit()

    hdr = await _login_admin(client, admin)

    # 1. Demand vs Stock
    r_dvs = await client.get(
        f"/api/v1/admin/dropshipping/inventory/demand-vs-stock?dropship_only=true&lead_days=7&q={prod.slug}",
        headers=hdr,
    )
    assert r_dvs.status_code == 200, r_dvs.text
    items = r_dvs.json()["items"]
    assert len(items) == 1
    row = items[0]
    assert row["partners_listing_count"] == 1
    assert row["units_awaiting_partner"] == 4
    assert row["units_delivered"] == 10
    assert row["units_returned"] == 2
    assert row["current_stock"] == 10
    assert row["stock_held_awaiting_partner"] == 4
    assert row["available_stock"] == 6
    assert row["low_stock_flag"] is True
    assert row["suggested_reorder_qty"] > 0

    # 2. Per-partner product report
    r_pp = await client.get(
        f"/api/v1/admin/dropshipping/inventory/partner-products?partner_id={prof.id}",
        headers=hdr,
    )
    assert r_pp.status_code == 200, r_pp.text
    pp = r_pp.json()["items"][0]
    assert pp["units_ordered"] == 16
    assert pp["customer_revenue"] == 21000
    assert pp["wholesale_total"] == 14000
    assert pp["partner_profit"] == 7000
    assert pp["rto_units"] == 2

    # 3. Held orders list
    r_held = await client.get("/api/v1/admin/dropshipping/inventory/held-orders", headers=hdr)
    assert r_held.status_code == 200, r_held.text
    assert r_held.json()["total_units_held_all"] >= 4
    assert any(h["order_number"] == o_wait.number for h in r_held.json()["items"])

    # 4. All .xlsx exports open cleanly in openpyxl
    for path in (
        "/api/v1/admin/dropshipping/inventory/demand-vs-stock/export.xlsx",
        "/api/v1/admin/dropshipping/inventory/partner-products/export.xlsx",
        "/api/v1/admin/dropshipping/inventory/held-orders/export.xlsx",
        "/api/v1/admin/dropshipping/inventory/catalog-import/template.xlsx",
    ):
        rx = await client.get(path, headers=hdr)
        assert rx.status_code == 200, f"Export failed for {path}"
        wb = load_workbook(BytesIO(rx.content))
        assert wb.active is not None and wb.active.max_row >= 1


@pytest.mark.asyncio
async def test_catalog_excel_import_preview_validation_confirm_and_undo(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    suffix = uuid.uuid4().hex[:5]
    admin = User(
        email=f"imp-admin-{suffix}@implesia.com",
        full_name="Import Admin",
        role=UserRole.SUPERADMIN.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    prod = Product(
        slug=f"imp-sku-{suffix}",
        title="Importable Cable",
        category="gadget",
        status="available",
        price=500,
        cost_price=Decimal("300.00"),
        dropship_price=350,
        min_sell_price=400,
        max_sell_price=600,
        allow_dropshipping=False,
        quantity=25,
        published=True,
        content={},
    )
    db_session.add_all([admin, prod])
    await db_session.commit()
    prod_id = prod.id
    sku = prod.slug

    hdr = await _login_admin(client, admin)

    # Preview with 1 valid row + 3 invalid rows (below cost, min > max, unknown SKU)
    xlsx_bytes = _make_xlsx(
        ["sku", "allow_dropshipping", "dropship_price", "min_sell_price", "max_sell_price"],
        [
            [sku, "true", 380, 450, 700],  # valid
            [sku, "true", 250, 450, 700],  # invalid: below cost_price 300
            [sku, "true", 380, 800, 700],  # invalid: min > max
            ["NON-EXISTENT-SKU", "true", 400, 500, 700],  # invalid: unknown SKU
        ],
    )
    r_prev = await client.post(
        "/api/v1/admin/dropshipping/inventory/catalog-import/preview",
        files={
            "file": (
                "catalog.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=hdr,
    )
    assert r_prev.status_code == 200, r_prev.text
    prev = r_prev.json()
    assert prev["valid_rows"] == 1
    assert prev["invalid_rows"] == 3
    assert any("below cost_price" in e for e in prev["rows"][1]["errors"])
    assert any(
        "min_sell_price cannot exceed max_sell_price" in e for e in prev["rows"][2]["errors"]
    )
    assert any("Unknown SKU" in e for e in prev["rows"][3]["errors"])

    # Confirm valid row
    r_conf = await client.post(
        "/api/v1/admin/dropshipping/inventory/catalog-import/confirm",
        json={
            "filename": "catalog.xlsx",
            "rows": [
                {
                    "product_id": str(prod_id),
                    "sku": sku,
                    "allow_dropshipping": True,
                    "dropship_price": 380,
                    "min_sell_price": 450,
                    "max_sell_price": 700,
                }
            ],
        },
        headers=hdr,
    )
    assert r_conf.status_code == 200, r_conf.text
    batch_id = r_conf.json()["id"]
    assert r_conf.json()["can_undo"] is True

    db_session.expire_all()
    p_after = await db_session.get(Product, prod_id)
    assert p_after is not None
    assert p_after.allow_dropshipping is True
    assert p_after.dropship_price == 380

    # One-click undo restores exact previous values
    r_undo = await client.post(
        f"/api/v1/admin/dropshipping/inventory/catalog-import/batches/{batch_id}/undo",
        headers=hdr,
    )
    assert r_undo.status_code == 200, r_undo.text
    assert r_undo.json()["can_undo"] is False

    db_session.expire_all()
    p_reverted = await db_session.get(Product, prod_id)
    assert p_reverted is not None
    assert p_reverted.allow_dropshipping is False
    assert p_reverted.dropship_price == 350
    assert p_reverted.min_sell_price == 400
    assert p_reverted.max_sell_price == 600


@pytest.mark.asyncio
async def test_out_of_stock_blocked_on_storefront_and_optional_low_stock_alert(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    suffix = uuid.uuid4().hex[:5]
    now = datetime.now(UTC)

    partner = User(
        email=f"oos-p-{suffix}@implesia.com",
        phone=f"01788{suffix}",
        full_name="Partner OOS",
        role=UserRole.DROPSHIPPER.value,
        password_hash=hash_password("Pass1234!"),
        is_active=True,
    )
    db_session.add(partner)
    await db_session.flush()

    prof = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        tier="trusted",
        shop_slug=f"oos-shop-{suffix}",
        shop_name="OOS Shop",
        shop_phone="01811112222",
        payout_method="bkash",
        payout_account_number="01811112222",
        payout_account_name="Partner OOS",
        auto_forward_orders=False,
    )
    db_session.add(prof)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=prof.id,
        slug=f"oos-store-{suffix}",
        is_published=True,
        published_at=now,
        brand_config={"shop_name": "OOS Shop", "phone": "01811112222"},
    )
    db_session.add(store)
    await db_session.flush()

    oos_prod = Product(
        slug=f"oos-item-{suffix}",
        title="Out of Stock Speaker",
        category="gadget",
        status="available",
        price=1200,
        dropship_price=900,
        allow_dropshipping=True,
        quantity=0,
        published=True,
        content={},
    )
    db_session.add(oos_prod)
    await db_session.flush()

    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id, product_id=oos_prod.id, selling_price=1200, is_active=True
        )
    )
    oos_prod_id = oos_prod.id
    partner_id = partner.id
    store_slug = store.slug
    await db_session.commit()

    # 1. Partner storefront refuses out-of-stock item with 409
    r_ord = await client.post(
        f"/api/v1/public/stores/{store_slug}/orders",
        json={
            "customer_name": "OOS Buyer",
            "phone": "01799998888",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 5",
            "delivery_zone": "inside",
            "items": [{"product_id": str(oos_prod_id), "quantity": 1}],
        },
        headers={"Idempotency-Key": f"idem-oos-{uuid.uuid4().hex}"},
    )
    assert r_ord.status_code == 409, r_ord.text

    # 2. Low-stock partner notification is OFF by default (0 sent), sends when ON
    p1 = await db_session.get(Product, oos_prod_id)
    assert p1 is not None
    sent_off = await inv_service.notify_partners_low_stock_if_enabled(db_session, p1)
    assert sent_off == 0

    settings_row = await db_session.get(DropshippingSettings, 1)
    assert settings_row is not None
    settings_row.notify_partners_on_low_stock = True
    await db_session.commit()

    oos_prod_fresh = await db_session.get(Product, oos_prod_id)
    assert oos_prod_fresh is not None
    sent_on = await inv_service.notify_partners_low_stock_if_enabled(db_session, oos_prod_fresh)
    await db_session.commit()
    assert sent_on == 1

    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == partner_id)
        )
    ).all()
    assert len(notifs) == 1
