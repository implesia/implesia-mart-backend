"""Phase 6B tests: self-cancel, return/replacement with private photos, reorder, and XML feed."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderItem, OrderStatus
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.user import UserCreate
from app.services import telegram_notify, user_service
from tests.conftest import TEST_PASSWORD

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0128_PATH = BACKEND_ROOT / "alembic" / "versions" / "0137_p6b_customer_feed.py"

# Minimal valid PNG header bytes for private photo upload tests
_VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _load_0128() -> Any:
    spec = importlib.util.spec_from_file_location("mig_0137_p6b", MIGRATION_0128_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0137_upgrade_and_downgrade() -> None:
    """Migration 0128 upgrades on empty DB and downgrades cleanly."""
    mod = _load_0128()
    assert mod.revision == "0137"
    assert mod.down_revision == "0136"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id TEXT PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE orders (id TEXT PRIMARY KEY)"))
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.op = Operations(ctx)
            mod.upgrade()
            insp = sa.inspect(conn)
            assert "customer_return_requests" in insp.get_table_names()
            mod.downgrade()
            insp_after = sa.inspect(conn)
            assert "customer_return_requests" not in insp_after.get_table_names()
            assert "orders" in insp_after.get_table_names()


async def _create_customer_and_login(
    db: AsyncSession, client: AsyncClient, email: str
) -> tuple[User, dict[str, str]]:
    user = await user_service.create_user(
        db,
        UserCreate(
            email=email,
            full_name="Test Customer",
            password=TEST_PASSWORD,
            role=UserRole.CUSTOMER,
        ),
    )
    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


async def _make_product(
    db: AsyncSession,
    *,
    title: str,
    slug: str,
    price: int,
    compare_at_price: int | None = None,
    quantity: int = 10,
    published: bool = True,
    status: str = "available",
    subtitle: str = "Quality electronics",
) -> Product:
    product = Product(
        id=uuid.uuid4(),
        slug=slug,
        title=title,
        subtitle=subtitle,
        image_src="/media/products/test-gadget.jpg",
        price=price,
        compare_at_price=compare_at_price,
        quantity=quantity,
        published=published,
        status=status,
        content={},
    )
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product


async def _make_order(
    db: AsyncSession,
    *,
    user: User,
    product: Product,
    number: str,
    status: OrderStatus,
    unit_price: int,
    quantity: int = 2,
    delivered_at: datetime | None = None,
) -> Order:
    order = Order(
        id=uuid.uuid4(),
        number=number,
        source="cart",
        delivery_zone="inside",
        user_id=user.id,
        status=status,
        customer_name="Test Customer",
        phone="01711000001",
        district="Dhaka",
        area="Dhanmondi",
        address="House 12, Road 5",
        payment_method="cod",
        subtotal=unit_price * quantity,
        shipping=60,
        total=unit_price * quantity + 60,
        paid_amount=0,
        due_amount=unit_price * quantity + 60,
        delivered_at=delivered_at,
    )
    order.items.append(
        OrderItem(
            product_id=product.id,
            title=product.title,
            slug=product.slug,
            image_src=product.image_src,
            unit_price=unit_price,
            quantity=quantity,
            line_total=unit_price * quantity,
        )
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order


@pytest.mark.asyncio
async def test_customer_self_cancel_new_vs_confirmed(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, headers = await _create_customer_and_login(
        db_session, client, "selfcancel@example.com"
    )
    product = await _make_product(
        db_session,
        title="USB-C Fast Charger",
        slug="usb-c-fast-charger",
        price=850,
        quantity=8,
    )
    new_order = await _make_order(
        db_session,
        user=user,
        product=product,
        number="IM-CANCEL-001",
        status=OrderStatus.NEW,
        unit_price=850,
        quantity=2,
    )
    await _make_order(
        db_session,
        user=user,
        product=product,
        number="IM-CANCEL-002",
        status=OrderStatus.CONFIRMED,
        unit_price=850,
        quantity=1,
    )

    # 1. Self-cancel on "new" order succeeds and restores stock via canonical update_order
    res = await client.post(
        "/api/v1/customer/orders/IM-CANCEL-001/cancel",
        json={"reason": "Ordered wrong wattage by mistake"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["order_number"] == "IM-CANCEL-001"
    assert body["status"] == "cancelled"

    await db_session.refresh(new_order)
    await db_session.refresh(product)
    assert new_order.status == OrderStatus.CANCELLED
    assert "Ordered wrong wattage by mistake" in new_order.notes
    assert product.quantity == 10  # 8 + 2 restored

    # 2. Self-cancel on "confirmed" order is refused with 409 Conflict
    res2 = await client.post(
        "/api/v1/customer/orders/IM-CANCEL-002/cancel",
        json={"reason": "Changed my mind"},
        headers=headers,
    )
    assert res2.status_code == 409, res2.text


@pytest.mark.asyncio
async def test_customer_return_request_private_photo_window_and_admin_review(
    db_session: AsyncSession,
    client: AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(settings, "private_media_root", tmp_path / "private_media")
    monkeypatch.setattr(settings, "return_window_days", 3)

    tg_alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(telegram_notify, "enabled", lambda: True)

    async def _fake_tg(ref: str, text: str, **_kwargs: Any) -> None:
        tg_alerts.append((ref, text))

    monkeypatch.setattr(telegram_notify, "send_message", _fake_tg)

    user, cust_headers = await _create_customer_and_login(
        db_session, client, "returner@example.com"
    )
    product = await _make_product(
        db_session,
        title="Bluetooth Neckband",
        slug="bluetooth-neckband",
        price=1200,
    )
    fresh_order = await _make_order(
        db_session,
        user=user,
        product=product,
        number="IM-RET-001",
        status=OrderStatus.DELIVERED,
        unit_price=1200,
        quantity=1,
        delivered_at=datetime.now(UTC) - timedelta(days=1),
    )
    old_order = await _make_order(
        db_session,
        user=user,
        product=product,
        number="IM-RET-OLD",
        status=OrderStatus.DELIVERED,
        unit_price=1200,
        quantity=1,
        delivered_at=datetime.now(UTC) - timedelta(days=6),
    )

    # 1. Upload private evidence photo (must NOT be under public /media)
    up_res = await client.post(
        "/api/v1/customer/returns/upload-photo",
        files={"file": ("damage.png", _VALID_PNG_BYTES, "image/png")},
        headers=cust_headers,
    )
    assert up_res.status_code == 200, up_res.text
    up_body = up_res.json()
    assert up_body["upload_token"]
    assert "/media/" not in up_body["preview_url"]
    assert "signed?token=" in up_body["preview_url"]

    # 2. Submit return request within 3-day window
    ret_res = await client.post(
        f"/api/v1/customer/orders/{fresh_order.number}/return",
        json={
            "request_type": "replacement",
            "reason": "Left earbud has no audio output",
            "photo_tokens": [up_body["upload_token"]],
        },
        headers=cust_headers,
    )
    assert ret_res.status_code == 201, ret_res.text
    ret_body = ret_res.json()
    assert ret_body["status"] == "pending"
    assert ret_body["request_type"] == "replacement"
    assert ret_body["photo_count"] == 1
    assert len(tg_alerts) == 1
    assert "No automatic refund" in tg_alerts[0][1]

    # 3. Expired return window (> 3 days) is rejected with 422
    old_res = await client.post(
        f"/api/v1/customer/orders/{old_order.number}/return",
        json={
            "request_type": "return",
            "reason": "Too late to return",
            "photo_tokens": [],
        },
        headers=cust_headers,
    )
    assert old_res.status_code == 422, old_res.text

    # 4. Admin sees it in queue & approves with note (no automatic refund)
    q_res = await client.get("/api/v1/admin/orders/returns", headers=auth_headers)
    assert q_res.status_code == 200, q_res.text
    assert any(item["id"] == ret_body["id"] for item in q_res.json()["items"])

    rev_res = await client.patch(
        f"/api/v1/admin/orders/returns/{ret_body['id']}",
        json={"status": "approved", "admin_note": "Send back via Steadfast; replacement queued."},
        headers=auth_headers,
    )
    assert rev_res.status_code == 200, rev_res.text
    assert rev_res.json()["status"] == "approved"

    # Verify customer notification created and order paid_amount untouched (no auto refund)
    await db_session.refresh(fresh_order)
    assert fresh_order.paid_amount == 0
    await db_session.refresh(user)
    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == user.id)
        )
    ).all()
    assert any(n.type == "return_update" for n in notifs)


@pytest.mark.asyncio
async def test_customer_reorder_adds_live_price_and_skips_oos(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, headers = await _create_customer_and_login(
        db_session, client, "reorder@example.com"
    )
    live_prod = await _make_product(
        db_session,
        title="Smart LED Bulb",
        slug="smart-led-bulb",
        price=650,  # Current live price is 650 (was 500 when originally ordered)
        quantity=12,
    )
    oos_prod = await _make_product(
        db_session,
        title="Discontinued Adapter",
        slug="discontinued-adapter",
        price=300,
        quantity=0,
        status="available",
    )

    order = Order(
        id=uuid.uuid4(),
        number="IM-REORDER-001",
        source="cart",
        delivery_zone="inside",
        user_id=user.id,
        status=OrderStatus.DELIVERED,
        customer_name="Test Customer",
        phone="01711000002",
        district="Dhaka",
        area="Mirpur",
        address="Road 1",
        payment_method="cod",
        subtotal=800,
        shipping=60,
        total=860,
        paid_amount=860,
        due_amount=0,
    )
    order.items.append(
        OrderItem(
            product_id=live_prod.id,
            title=live_prod.title,
            slug=live_prod.slug,
            image_src=live_prod.image_src,
            unit_price=500,  # Historical price
            quantity=2,
            line_total=1000,
        )
    )
    order.items.append(
        OrderItem(
            product_id=oos_prod.id,
            title=oos_prod.title,
            slug=oos_prod.slug,
            image_src=oos_prod.image_src,
            unit_price=300,
            quantity=1,
            line_total=300,
        )
    )
    db_session.add(order)
    await db_session.commit()

    res = await client.post(
        f"/api/v1/customer/orders/{order.number}/reorder",
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["added_count"] == 1
    assert body["skipped_count"] == 1

    # Confirm user's persisted cart contains live_prod at current live price 650
    from app.services import cart_service

    user_cart = await cart_service.get_cart(db_session, cart_service.Shopper(user=user))
    assert len(user_cart.items) == 1
    assert user_cart.items[0].slug == "smart-led-bulb"
    assert user_cart.items[0].quantity == 2
    assert user_cart.items[0].unit_price == 650


@pytest.mark.asyncio
async def test_product_xml_feed_validity(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    await _make_product(
        db_session,
        title="<b>TWS Earbuds</b>   Pro  ",
        slug="tws-earbuds-pro",
        price=1450,
        compare_at_price=1800,
        quantity=5,
        published=True,
        status="available",
        subtitle="<p>Active noise cancellation</p>",
    )
    await _make_product(
        db_session,
        title="Hidden Draft Item",
        slug="hidden-draft-item",
        price=999,
        quantity=5,
        published=False,
        status="available",
    )
    await _make_product(
        db_session,
        title="Zero Stock Item",
        slug="zero-stock-item",
        price=999,
        quantity=0,
        published=True,
        status="available",
    )

    res = await client.get("/api/v1/feeds/products.xml")
    assert res.status_code == 200, res.text
    assert "application/xml" in res.headers["content-type"]

    root = ET.fromstring(res.text)
    assert root.tag == "rss"
    channel = root.find("channel")
    assert channel is not None
    items = channel.findall("item")
    assert len(items) == 1

    ns = {"g": "http://base.google.com/ns/1.0"}
    item = items[0]
    assert item.findtext("g:title", namespaces=ns) == "TWS Earbuds Pro"
    assert item.findtext("g:description", namespaces=ns) == "Active noise cancellation"
    assert item.findtext("g:availability", namespaces=ns) == "in_stock"
    assert item.findtext("g:price", namespaces=ns) == "1800.00 BDT"
    assert item.findtext("g:sale_price", namespaces=ns) == "1450.00 BDT"
    assert item.findtext("g:link", namespaces=ns, default="").endswith("/products/tws-earbuds-pro")
