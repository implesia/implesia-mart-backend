"""Tests for Phase 8 (F3B): Customer order tracking on partner storefront theme."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.courier import CourierShipment
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.order import Order, OrderItem
from app.models.user import User, UserRole
from app.services.dropship_tracking_service import (
    create_order_tracking_token,
    map_order_status_to_timeline,
    verify_order_tracking_token,
)

TEST_PASSWORD = "Password123!"


async def _seed_store_with_order(
    db: AsyncSession,
    *,
    slug: str,
    order_number: str,
    phone: str = "01712345678",
    status: str = "shipped",
    is_published: bool = True,
    courier_status: str | None = "in_transit",
) -> tuple[str, str]:
    email = f"ds-{uuid.uuid4().hex[:8]}@example.com"
    user = User(
        email=email,
        full_name="Partner Track",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_name="Dhaka Tech Hub",
        shop_slug=slug,
        shop_phone="01700000001",
        available_balance=0,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=slug,
        is_published=is_published,
        brand_config={"shop_name": "Dhaka Tech Hub", "phone": "01700000001"},
    )
    db.add(store)

    order = Order(
        number=order_number,
        source="direct",
        status=status,
        customer_name="Rahim Mia",
        phone=phone,
        district="Dhaka",
        area="Mirpur",
        address="House 12, Road 4",
        delivery_zone="inside_dhaka",
        subtotal=1800,
        shipping=70,
        total=1870,
        notes="INTERNAL_SECRET_NOTE_DO_NOT_LEAK",
        dropshipper_id=user.id,
        dropship_wholesale_total=1200,
        dropship_profit_amount=600,
    )
    db.add(order)
    await db.flush()

    db.add(
        OrderItem(
            order_id=order.id,
            title="Wireless Earbuds Pro",
            slug="wireless-earbuds-pro",
            unit_price=900,
            quantity=2,
            line_total=1800,
            selection=[{"name": "Color", "value": "Black"}],
        )
    )
    if courier_status is not None:
        db.add(
            CourierShipment(
                order_id=order.id,
                provider="steadfast",
                invoice=order_number,
                tracking_code="SF-TRK-9988",
                cod_amount=1870,
                delivery_status=courier_status,
            )
        )
    await db.commit()
    return email, order_number


def test_tracking_token_roundtrip_and_tamper_rejection() -> None:
    token = create_order_tracking_token("my-shop", "IM-2026-0001")
    assert verify_order_tracking_token("my-shop", token) == "IM-2026-0001"
    assert verify_order_tracking_token("other-shop", token) is None
    assert verify_order_tracking_token("my-shop", token + "x") is None
    assert verify_order_tracking_token("my-shop", "invalid") is None


def test_status_timeline_mapping_edge_cases() -> None:
    now = datetime.now(UTC)

    key, _bn, _en, steps = map_order_status_to_timeline(
        "shipped", courier_status="out_for_delivery", created_at=now, updated_at=now
    )
    assert key == "out_for_delivery"
    assert any(s.key == "out_for_delivery" and s.current for s in steps)

    key_c, _bn_c, _en_c, steps_c = map_order_status_to_timeline(
        "cancelled", created_at=now, updated_at=now
    )
    assert key_c == "cancelled"
    assert len(steps_c) == 2 and steps_c[-1].key == "cancelled"

    key_u, bn_u, en_u, _steps_u = map_order_status_to_timeline(
        "super_secret_internal_status_99", created_at=now, updated_at=now
    )
    assert key_u == "placed"
    assert "super_secret" not in bn_u and "super_secret" not in en_u


@pytest.mark.asyncio
async def test_public_tracking_token_phone_privacy_and_anti_enumeration(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    slug = f"track-shop-{uuid.uuid4().hex[:6]}"
    order_no = f"IM-TRK-{uuid.uuid4().hex[:6].upper()}"
    email, _ = await _seed_store_with_order(db_session, slug=slug, order_number=order_no)

    # 1. Lookup by order_number + phone (+880 normalization)
    r_phone = await client.post(
        f"/api/v1/public/stores/{slug}/order-tracking",
        json={"order_number": order_no.lower(), "phone": "+8801712345678"},
    )
    assert r_phone.status_code == 200
    assert r_phone.headers.get("cache-control") == "no-store"
    assert "noindex" in (r_phone.headers.get("x-robots-tag") or "")
    body = r_phone.json()
    assert body["order_number"] == order_no
    assert body["status_key"] == "handed_to_courier"
    assert body["courier_name"] == "Steadfast"
    assert body["tracking_code"] == "SF-TRK-9988"
    assert body["items"][0]["variant_label"] == "Black"
    # Privacy: never leak Implesia, wholesale, profit, or internal notes
    raw = r_phone.text.lower()
    assert "implesia" not in raw
    assert "internal_secret_note" not in raw
    assert "wholesale" not in raw
    assert "1200" not in raw

    # 2. Anti-enumeration: wrong phone & unknown order produce identical 404 message
    r_bad_phone = await client.post(
        f"/api/v1/public/stores/{slug}/order-tracking",
        json={"order_number": order_no, "phone": "01799999999"},
    )
    r_missing = await client.post(
        f"/api/v1/public/stores/{slug}/order-tracking",
        json={"order_number": "IM-DOES-NOT-EXIST", "phone": "01712345678"},
    )
    assert r_bad_phone.status_code == 404
    assert r_missing.status_code == 404
    assert r_bad_phone.json() == r_missing.json()

    # 3. Partner tracking-link endpoint + signed token lookup
    login_res = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert login_res.status_code == 200
    auth_headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

    r_link = await client.get(
        f"/api/v1/dropshipper/orders/{order_no}/tracking-link",
        headers=auth_headers,
    )
    assert r_link.status_code == 200
    link_data = r_link.json()
    assert f"/s/{slug}/order-status?token=" in link_data["tracking_url"]
    assert "wa.me/8801712345678" in link_data["whatsapp_url"]
    assert order_no in link_data["message_bn"]

    token = link_data["tracking_url"].split("token=", 1)[1]
    r_tok = await client.post(
        f"/api/v1/public/stores/{slug}/order-tracking",
        json={"token": token},
    )
    assert r_tok.status_code == 200
    assert r_tok.json()["order_number"] == order_no

    # 4. Cross-store isolation
    other_slug = f"other-shop-{uuid.uuid4().hex[:6]}"
    await _seed_store_with_order(
        db_session,
        slug=other_slug,
        order_number=f"IM-OTH-{uuid.uuid4().hex[:6].upper()}",
    )
    r_cross = await client.post(
        f"/api/v1/public/stores/{other_slug}/order-tracking",
        json={"order_number": order_no, "phone": "01712345678"},
    )
    assert r_cross.status_code == 404
    assert r_cross.json() == r_bad_phone.json()
