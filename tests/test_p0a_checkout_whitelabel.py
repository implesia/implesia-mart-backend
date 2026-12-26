"""Phase 0A-2 tests: Turnstile on partner storefront checkout, white-label
notifications & SMS links, and public dropshipping settings."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderStatus
from app.services import customer_notify, notification_service, turnstile
from tests.conftest import TEST_PASSWORD
from tests.test_dropshipper_storefronts import (
    _create_approved_dropshipper,
    _create_dropship_product,
)
from tests.test_turnstile import _IP, _SECRET, _TOKEN, _assert_failed, _enable, _Recorder


async def _setup_published_store(
    client: AsyncClient,
    auth_headers: dict[str, str],
    *,
    phone: str = "01733110001",
    email: str = "partner-p0a@example.com",
    shop_name: str = "Gadget Hub BD",
    slug: str = "gadget-hub-bd",
) -> tuple[dict[str, str], str, dict[str, Any]]:
    partner_headers, _profile_id = await _create_approved_dropshipper(
        client,
        auth_headers,
        phone=phone,
        email=email,
        shop_name=shop_name,
    )
    prod = await _create_dropship_product(
        client,
        auth_headers,
        title="Wireless Earbuds Pro",
        cost_price=600,
        dropship_price=900,
        retail_price=1450,
        min_sell_price=950,
        max_sell_price=2200,
        quantity=25,
    )
    imp = await client.post(
        "/api/v1/dropshipper/store/products",
        headers=partner_headers,
        json={"items": [{"product_id": prod["id"], "selling_price": 1350}]},
    )
    assert imp.status_code in (200, 201), imp.text

    pub = await client.patch(
        "/api/v1/dropshipper/store",
        headers=partner_headers,
        json={"slug": slug, "is_published": True},
    )
    assert pub.status_code == 200, pub.text
    return partner_headers, slug, prod


def _store_order_payload(product_id: str, **extra: object) -> dict[str, object]:
    body: dict[str, object] = {
        "items": [{"product_id": product_id, "quantity": 1}],
        "customer_name": "Karim Uddin",
        "phone": "01755112233",
        "district": "Dhaka",
        "area": "Dhanmondi",
        "address": "House 14, Road 6",
    }
    body.update(extra)
    return body


# ---------------------------------------------------------------------------
# 1. Turnstile on partner storefront checkout & landing-funnel order endpoint
# ---------------------------------------------------------------------------


async def test_storefront_order_fails_closed_in_production_without_secret(
    client: AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, slug, prod = await _setup_published_store(client, auth_headers, slug="prod-fail-closed")
    _enable(monkeypatch, secret="", environment="production")

    res = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json=_store_order_payload(prod["id"], turnstile_token=_TOKEN),
    )
    _assert_failed(res)


async def test_storefront_order_rejects_missing_and_invalid_turnstile_token(
    client: AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, slug, prod = await _setup_published_store(
        client,
        auth_headers,
        phone="01733110002",
        email="partner-p0a-2@example.com",
        slug="ts-reject-shop",
    )
    _enable(monkeypatch, secret=_SECRET, environment="production")
    recorder = _Recorder()
    recorder.install(monkeypatch)

    # Missing token -> 400 turnstile_failed, no outbound siteverify call
    missing = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json=_store_order_payload(prod["id"]),
    )
    _assert_failed(missing)
    assert recorder.posts == []

    # Blank token -> 400 turnstile_failed
    blank = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json=_store_order_payload(prod["id"], turnstile_token="   "),
    )
    _assert_failed(blank)
    assert recorder.posts == []

    # Rejected token -> siteverify called and returns 400 turnstile_failed
    recorder.payload = {"success": False, "error-codes": ["invalid-input-response"]}
    rejected = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json=_store_order_payload(prod["id"], turnstile_token=_TOKEN),
    )
    _assert_failed(rejected)
    assert len(recorder.posts) == 1

    # Quote endpoint does NOT require a Turnstile token
    quoted = await client.post(
        f"/api/v1/public/stores/{slug}/orders/quote",
        json={"items": [{"product_id": prod["id"], "quantity": 1}], "district": "Dhaka"},
    )
    assert quoted.status_code == 200, quoted.text


async def test_storefront_order_succeeds_with_valid_turnstile_and_replays_idempotently(
    client: AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, slug, prod = await _setup_published_store(
        client,
        auth_headers,
        phone="01733110003",
        email="partner-p0a-3@example.com",
        slug="ts-ok-shop",
    )
    _enable(monkeypatch, secret=_SECRET, environment="production")
    recorder = _Recorder()
    recorder.payload = {"success": True}
    recorder.install(monkeypatch)

    idem = f"sf-turnstile-{uuid.uuid4().hex}"
    placed = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": idem, "CF-Connecting-IP": _IP},
        json=_store_order_payload(prod["id"], turnstile_token=f"  {_TOKEN}  "),
    )
    assert placed.status_code == 201, placed.text
    order_number = placed.json()["order_number"]
    assert len(recorder.posts) == 1
    url, form = recorder.posts[0]
    assert url == turnstile.SITEVERIFY_URL
    assert form == {"secret": _SECRET, "response": _TOKEN, "remoteip": _IP}

    # Replay with the same Idempotency-Key must NOT call siteverify again or require a new token
    replayed = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": idem},
        json=_store_order_payload(prod["id"]),
    )
    assert replayed.status_code == 201, replayed.text
    assert replayed.json()["order_number"] == order_number
    assert len(recorder.posts) == 1


# ---------------------------------------------------------------------------
# 2. White-label: no Implesia account notification & partner-branded SMS/link
# ---------------------------------------------------------------------------


async def test_dropship_order_never_creates_implesia_customer_notification_by_phone(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    buyer_phone = "01788990011"
    # Buyer has an Implesia Mart retail account with the same phone number
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Implesia Buyer",
            "phone": buyer_phone,
            "email": "implesia-buyer@example.com",
            "password": TEST_PASSWORD,
        },
    )
    assert reg.status_code == 201, reg.text
    from app.models.user import User

    buyer_id = await db_session.scalar(select(User.id).where(User.phone == buyer_phone))
    assert buyer_id is not None

    _, slug, prod = await _setup_published_store(
        client,
        auth_headers,
        phone="01733110004",
        email="partner-p0a-4@example.com",
        shop_name="Dhaka Tech Zone",
        slug="dhaka-tech-zone",
    )

    placed = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json=_store_order_payload(prod["id"], phone=buyer_phone),
    )
    assert placed.status_code == 201, placed.text
    order_number = placed.json()["order_number"]

    order = await db_session.scalar(select(Order).where(Order.number == order_number))
    assert order is not None
    assert order.dropshipper_id is not None

    # Direct call to create_order_status_notification must return None
    res = await notification_service.create_order_status_notification(
        db_session, order, OrderStatus.CONFIRMED.value
    )
    assert res is None

    # Admin status update with notify_customer=True must also create zero Implesia notifications
    upd = await client.patch(
        f"/api/v1/admin/orders/{order.id}",
        headers=auth_headers,
        json={"status": "confirmed", "notify_customer": True},
    )
    assert upd.status_code == 200, upd.text

    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == buyer_id)
        )
    ).all()
    assert notifs == []


async def test_retail_order_still_creates_implesia_customer_notification_by_phone(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    buyer_phone = "01788990022"
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Retail Buyer",
            "phone": buyer_phone,
            "email": "retail-buyer@example.com",
            "password": TEST_PASSWORD,
        },
    )
    assert reg.status_code == 201, reg.text
    from app.models.user import User

    buyer_id = await db_session.scalar(select(User.id).where(User.phone == buyer_phone))
    assert buyer_id is not None

    prod = await _create_dropship_product(
        client,
        auth_headers,
        title="Retail Smart Watch",
        retail_price=1990,
    )
    placed = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json={
            "source": "direct",
            "items": [{"product_id": prod["id"], "quantity": 1}],
            "customer_name": "Retail Buyer",
            "phone": buyer_phone,
            "email": "",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 5, Road 2",
        },
    )
    assert placed.status_code == 201, placed.text

    notifs = (
        await db_session.scalars(
            select(CustomerNotification).where(CustomerNotification.user_id == buyer_id)
        )
    ).all()
    assert len(notifs) == 1
    assert notifs[0].type == "order_status"


async def test_customer_sms_uses_partner_brand_and_store_status_url_for_dropship_orders(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "admin_base_url", "https://mart.implesia.com")
    monkeypatch.setattr(settings, "customer_sms_enabled", True)
    monkeypatch.setattr(settings, "customer_sms_on_confirmed", True)
    monkeypatch.setattr(settings, "customer_sms_on_shipped", True)

    _, slug, prod = await _setup_published_store(
        client,
        auth_headers,
        phone="01733110005",
        email="partner-p0a-5@example.com",
        shop_name="Apex Gadgets BD",
        slug="apex-gadgets-bd",
    )

    placed = await client.post(
        f"/api/v1/public/stores/{slug}/orders",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json=_store_order_payload(prod["id"], phone="01788990033"),
    )
    assert placed.status_code == 201, placed.text
    order_number = placed.json()["order_number"]

    order = await db_session.scalar(select(Order).where(Order.number == order_number))
    assert order is not None

    # Unit checks for confirmed + shipped dropship SMS
    msg_confirmed = customer_notify.build_message(
        order,
        OrderStatus.CONFIRMED.value,
        store_slug=slug,
        brand_name="Apex Gadgets BD",
    )
    assert msg_confirmed.startswith("Apex Gadgets BD:")
    assert f"https://mart.implesia.com/s/{slug}/order-status?number={order_number}" in msg_confirmed
    assert "Implesia" not in msg_confirmed
    assert "https://mart.implesia.com/order-status" not in msg_confirmed

    order.courier_name = "Steadfast"
    order.tracking_number = "SF12345"
    msg_shipped = customer_notify.build_message(
        order,
        OrderStatus.SHIPPED.value,
        store_slug=slug,
        brand_name="Apex Gadgets BD",
    )
    assert msg_shipped.startswith("Apex Gadgets BD:")
    assert f"https://mart.implesia.com/s/{slug}/order-status?number={order_number}" in msg_shipped
    assert "Implesia" not in msg_shipped

    # If store_slug is absent on a dropship order, NEVER fall back to Implesia's /order-status
    msg_no_slug = customer_notify.build_message(
        order,
        OrderStatus.CONFIRMED.value,
        store_slug=None,
        brand_name="Apex Gadgets BD",
    )
    assert "Implesia" not in msg_no_slug
    assert "/order-status" not in msg_no_slug

    # End-to-end admin confirm triggers customer_notify.schedule with partner URL
    sent: list[tuple[str, str]] = []

    class _CaptureProvider:
        name = "log"

        async def send(self, *, phone: str, text: str) -> str:
            sent.append((phone, text))
            return "logged"

    monkeypatch.setattr(customer_notify, "get_provider", lambda: _CaptureProvider())
    upd = await client.patch(
        f"/api/v1/admin/orders/{order.id}",
        headers=auth_headers,
        json={"status": "confirmed"},
    )
    assert upd.status_code == 200, upd.text
    assert len(sent) == 1
    _sent_phone, sent_text = sent[0]
    assert "Apex Gadgets BD:" in sent_text
    assert f"https://mart.implesia.com/s/{slug}/order-status?number={order_number}" in sent_text
    assert "Implesia" not in sent_text


# ---------------------------------------------------------------------------
# 3. Public dropshipping settings endpoint
# ---------------------------------------------------------------------------


async def test_public_dropshipping_settings_reflects_live_values_without_internal_fields(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    res = await client.get("/api/v1/public/dropshipping/settings")
    assert res.status_code == 200, res.text
    data = res.json()
    assert "payout_unlock_days" in data
    assert "min_withdrawal_amount" in data
    assert "registration_fee" in data
    assert "enabled" in data
    assert "payout_methods" in data
    # negative_wallet_limit is intentionally exposed for the public /dropshipper/policy page
    # so applicants can read the live negative-balance threshold before accepting the policy.
    assert "negative_wallet_limit" in data
    # Never expose internal risk/fee settings publicly
    assert "rto_fixed_fee" not in data
    assert "platform_fee_percent" not in data
    assert "auto_suspend_max_rto_percent" not in data
    assert "auto_suspend_min_orders" not in data

    patch = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=auth_headers,
        json={"payout_unlock_days": 5, "min_withdrawal_amount": 750},
    )
    assert patch.status_code == 200, patch.text

    res2 = await client.get("/api/v1/public/dropshipping/settings")
    assert res2.status_code == 200, res2.text
    data2 = res2.json()
    assert data2["payout_unlock_days"] == 5
    assert data2["min_withdrawal_amount"] == 750
