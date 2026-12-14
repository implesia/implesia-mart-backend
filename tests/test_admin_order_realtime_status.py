"""Tests that admin order status changes publish realtime events to STAFF_ORDERS_CHANNEL."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient

from app.services.realtime_hub import STAFF_ORDERS_CHANNEL
from tests.test_products import _create


async def _place_online_order(
    client: AsyncClient, auth_headers: dict[str, str], *, phone: str
) -> dict[str, Any]:
    product = await _create(
        client, auth_headers, title="Realtime Test Item", price=900, quantity=10
    )
    res = await client.post(
        "/api/v1/orders",
        headers={"Idempotency-Key": f"rt-ord-{uuid.uuid4().hex}"},
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            "customer_name": "Realtime Customer",
            "phone": phone,
            "email": f"rt_{phone}@example.com",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 1, Road 2",
            "notes": "",
            "payment_method": "cod",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


async def test_admin_single_order_status_change_publishes_staff_realtime_event(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    order = await _place_online_order(client, auth_headers, phone="01700008801")

    with patch("app.services.order_service.realtime_hub.publish", new_callable=AsyncMock) as pub:
        # Note-only update without status change must NOT emit order.status_changed
        note_only = await client.patch(
            f"/api/v1/admin/orders/{order['id']}",
            headers=auth_headers,
            json={"notes": "Checked phone"},
        )
        assert note_only.status_code == 200, note_only.text
        assert pub.await_count == 0

        # Status change (even with notify_customer=False) MUST emit order.status_changed to admins
        changed = await client.patch(
            f"/api/v1/admin/orders/{order['id']}",
            headers=auth_headers,
            json={"status": "confirmed", "notify_customer": False},
        )
        assert changed.status_code == 200, changed.text
        assert pub.await_count == 1
        channel, event_type, data = pub.await_args_list[0].args
        assert channel == STAFF_ORDERS_CHANNEL
        assert event_type == "order.status_changed"
        assert data["order_id"] == order["id"]
        assert data["order_number"] == order["number"]
        assert data["status"] == "confirmed"
        assert data["source"] == "admin_update"


async def test_admin_bulk_order_status_change_publishes_staff_realtime_events(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    order_a = await _place_online_order(client, auth_headers, phone="01700008802")
    order_b = await _place_online_order(client, auth_headers, phone="01700008803")

    with patch("app.services.realtime_hub.realtime_hub.publish", new_callable=AsyncMock) as pub:
        res = await client.post(
            "/api/v1/admin/orders/bulk-status",
            headers=auth_headers,
            json={
                "ids": [order_a["id"], order_b["id"]],
                "status": "confirmed",
                "notify_customer": False,
            },
        )
        assert res.status_code == 200, res.text
        assert pub.await_count == 2
        published_ids = {call.args[2]["order_id"] for call in pub.await_args_list}
        assert published_ids == {order_a["id"], order_b["id"]}
        for call in pub.await_args_list:
            channel, event_type, data = call.args
            assert channel == STAFF_ORDERS_CHANNEL
            assert event_type == "order.status_changed"
            assert data["status"] == "confirmed"
            assert data["source"] == "admin_bulk_status"
