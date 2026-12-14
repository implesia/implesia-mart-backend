"""Tests that admin order status changes publish realtime events to staff and customer channels."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient

from app.core.security import decode_token
from app.services.realtime_hub import STAFF_ORDERS_CHANNEL, user_channel
from tests.test_products import _create


async def _register_customer(client: AsyncClient, phone: str) -> tuple[str, dict[str, str]]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Realtime Customer",
            "phone": phone,
            "email": f"rt_cust_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    token = body["access_token"]
    user_id = str(decode_token(token, expected_type="access")["sub"])
    return user_id, {"Authorization": f"Bearer {token}"}


async def _place_online_order(
    client: AsyncClient,
    auth_headers: dict[str, str],
    *,
    phone: str,
    customer_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    product = await _create(
        client, auth_headers, title="Realtime Test Item", price=900, quantity=10
    )
    req_headers: dict[str, str] = {"Idempotency-Key": f"rt-ord-{uuid.uuid4().hex}"}
    if customer_headers:
        req_headers.update(customer_headers)
    res = await client.post(
        "/api/v1/orders",
        headers=req_headers,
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


async def test_admin_status_change_publishes_to_customer_user_channel_when_notify_customer_false(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    user_id, customer_headers = await _register_customer(client, "01700008804")
    order_single = await _place_online_order(
        client, auth_headers, phone="01700008804", customer_headers=customer_headers
    )
    order_bulk = await _place_online_order(
        client, auth_headers, phone="01700008804", customer_headers=customer_headers
    )
    expected_user_ch = user_channel(user_id)

    with patch("app.services.order_service.realtime_hub.publish", new_callable=AsyncMock) as pub:
        changed = await client.patch(
            f"/api/v1/admin/orders/{order_single['id']}",
            headers=auth_headers,
            json={"status": "confirmed", "notify_customer": False},
        )
        assert changed.status_code == 200, changed.text
        assert pub.await_count == 2
        channels = [call.args[0] for call in pub.await_args_list]
        assert channels == [STAFF_ORDERS_CHANNEL, expected_user_ch]
        for call in pub.await_args_list:
            assert call.args[1] == "order.status_changed"
            assert call.args[2]["order_id"] == order_single["id"]
            assert call.args[2]["status"] == "confirmed"

    with patch("app.services.realtime_hub.realtime_hub.publish", new_callable=AsyncMock) as pub:
        bulk_res = await client.post(
            "/api/v1/admin/orders/bulk-status",
            headers=auth_headers,
            json={
                "ids": [order_bulk["id"]],
                "status": "confirmed",
                "notify_customer": False,
            },
        )
        assert bulk_res.status_code == 200, bulk_res.text
        assert pub.await_count == 2
        channels = [call.args[0] for call in pub.await_args_list]
        assert channels == [STAFF_ORDERS_CHANNEL, expected_user_ch]
        for call in pub.await_args_list:
            assert call.args[1] == "order.status_changed"
            assert call.args[2]["order_id"] == order_bulk["id"]
            assert call.args[2]["status"] == "confirmed"


async def test_admin_bulk_order_status_change_publishes_and_skips_noop(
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

        # Repeating bulk-status with the same target status is a no-op and must NOT publish.
        pub.reset_mock()
        noop = await client.post(
            "/api/v1/admin/orders/bulk-status",
            headers=auth_headers,
            json={
                "ids": [order_a["id"], order_b["id"]],
                "status": "confirmed",
                "notify_customer": False,
            },
        )
        assert noop.status_code == 200, noop.text
        assert pub.await_count == 0


async def test_unauthorized_and_non_admin_status_changes_rejected_with_zero_publishes(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    _, customer_headers = await _register_customer(client, "01700008805")
    order = await _place_online_order(client, auth_headers, phone="01700008805")

    with patch("app.services.realtime_hub.realtime_hub.publish", new_callable=AsyncMock) as pub:
        # Unauthenticated -> 401
        unauth_single = await client.patch(
            f"/api/v1/admin/orders/{order['id']}",
            json={"status": "confirmed"},
        )
        assert unauth_single.status_code == 401

        unauth_bulk = await client.post(
            "/api/v1/admin/orders/bulk-status",
            json={"ids": [order["id"]], "status": "confirmed"},
        )
        assert unauth_bulk.status_code == 401

        # Customer (non-admin role) -> 403
        cust_single = await client.patch(
            f"/api/v1/admin/orders/{order['id']}",
            headers=customer_headers,
            json={"status": "confirmed"},
        )
        assert cust_single.status_code == 403

        cust_bulk = await client.post(
            "/api/v1/admin/orders/bulk-status",
            headers=customer_headers,
            json={"ids": [order["id"]], "status": "confirmed"},
        )
        assert cust_bulk.status_code == 403

        assert pub.await_count == 0
