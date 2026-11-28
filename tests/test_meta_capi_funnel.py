"""Tests for P1 full-funnel Meta CAPI relay (ViewContent, AddToCart, InitiateCheckout, Purchase)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import SecretStr

from app.core.config import settings
from app.models.order import Order, OrderItem, OrderOrigin
from app.schemas.order import OrderTracking
from app.services import meta_capi


def test_build_funnel_event_body_includes_fbc_fbp_ip_and_event_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "meta_test_event_code", "TEST12345")

    for event_name in ("ViewContent", "AddToCart", "InitiateCheckout"):
        body = meta_capi.build_funnel_event_body(
            event_name=event_name,
            event_id=f"evt-{event_name.lower()}-1",
            event_source_url="https://mart.implesia.com/products/abc-123",
            fbc="fb.1.1700000000000.IwAR123456",
            fbp="fb.1.1700000000000.9876543210",
            client_ip="103.48.16.10",
            user_agent="Mozilla/5.0 TestBrowser",
            content_ids=["prod-1"],
            value=1490,
            num_items=2,
            email="Buyer@Example.com",
            phone="01712345678",
            customer_name="Tushar Ahmed",
        )
        assert body["test_event_code"] == "TEST12345"
        assert len(body["data"]) == 1
        event = body["data"][0]
        assert event["event_name"] == event_name
        assert event["event_id"] == f"evt-{event_name.lower()}-1"
        assert event["action_source"] == "website"
        assert event["event_source_url"] == "https://mart.implesia.com/products/abc-123"
        assert event["custom_data"]["currency"] == "BDT"
        assert event["custom_data"]["value"] == 1490.0
        assert event["custom_data"]["content_ids"] == ["prod-1"]
        assert event["custom_data"]["content_type"] == "product"
        assert event["custom_data"]["num_items"] == 2

        user_data = event["user_data"]
        assert user_data["fbc"] == "fb.1.1700000000000.IwAR123456"
        assert user_data["fbp"] == "fb.1.1700000000000.9876543210"
        assert user_data["client_ip_address"] == "103.48.16.10"
        assert user_data["client_user_agent"] == "Mozilla/5.0 TestBrowser"
        assert user_data["em"] == [meta_capi.hash_email("buyer@example.com")]
        assert user_data["ph"] == [meta_capi.hash_phone("01712345678")]
        assert "fn" in user_data and "ln" in user_data


def test_build_purchase_body_preserves_fbc_fbp_ip_and_purchase_event_id() -> None:
    order = Order(
        id=uuid.uuid4(),
        number="IM20260001",
        origin=OrderOrigin.ONLINE.value,
        customer_name="Tushar Ahmed",
        phone="01712345678",
        email="tushar@example.com",
        district="Dhaka",
        address="Road 10, Banani",
        subtotal=1500,
        shipping=70,
        total=1570,
        created_at=datetime(2026, 11, 28, 12, 0, tzinfo=UTC),
    )
    order.items = [
        OrderItem(
            id=uuid.uuid4(),
            product_id=uuid.uuid4(),
            title="Smart Watch",
            unit_price=1500,
            quantity=1,
            line_total=1500,
        )
    ]
    tracking = OrderTracking(
        fbc="fb.1.1700000000000.IwAR999",
        fbp="fb.1.1700000000000.1234567890",
        event_source_url="https://mart.implesia.com/checkout",
    )
    body = meta_capi.build_purchase_body(
        order,
        tracking,
        client_ip="103.48.16.25",
        user_agent="Mozilla/5.0 Mobile",
    )
    event = body["data"][0]
    assert event["event_name"] == "Purchase"
    assert event["event_id"] == "purchase_IM20260001"
    assert event["event_source_url"] == "https://mart.implesia.com/checkout"
    assert event["user_data"]["fbc"] == "fb.1.1700000000000.IwAR999"
    assert event["user_data"]["fbp"] == "fb.1.1700000000000.1234567890"
    assert event["user_data"]["client_ip_address"] == "103.48.16.25"
    assert event["user_data"]["client_user_agent"] == "Mozilla/5.0 Mobile"


async def test_capi_event_endpoint_accepts_and_dispatches(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, dict[str, Any]]] = []

    async def fake_send(event_id: str, body: dict[str, Any]) -> None:
        captured.append((event_id, body))

    monkeypatch.setattr(settings, "meta_pixel_id", "1149497531150111")
    monkeypatch.setattr(settings, "meta_capi_token", SecretStr("EAA-test-token"))
    monkeypatch.setattr(meta_capi, "send_funnel_event", fake_send)

    resp = await client.post(
        "/api/v1/analytics/capi-event",
        headers={
            "CF-Connecting-IP": "103.48.16.99",
            "User-Agent": "ImplesiaMobileTest/1.0",
        },
        json={
            "event_name": "ViewContent",
            "event_id": "evt-dedupe-uuid-001",
            "event_source_url": "https://mart.implesia.com/products/watch-1",
            "fbc": "fb.1.1700000000000.IwAR_TEST_CLICK",
            "fbp": "fb.1.1700000000000.5555555555",
            "content_ids": ["prod-abc"],
            "value": 1250,
            "num_items": 1,
        },
    )
    assert resp.status_code == 202
    assert resp.json() == {"accepted": True}
    assert len(captured) == 1
    sent_id, sent_body = captured[0]
    assert sent_id == "evt-dedupe-uuid-001"
    ev = sent_body["data"][0]
    assert ev["event_name"] == "ViewContent"
    assert ev["event_id"] == "evt-dedupe-uuid-001"
    assert ev["user_data"]["fbc"] == "fb.1.1700000000000.IwAR_TEST_CLICK"
    assert ev["user_data"]["fbp"] == "fb.1.1700000000000.5555555555"
    assert ev["user_data"]["client_ip_address"] == "103.48.16.99"
    assert ev["user_data"]["client_user_agent"] == "ImplesiaMobileTest/1.0"
