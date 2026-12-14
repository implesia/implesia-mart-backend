import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cart import Cart, CartItem
from app.models.user import User, UserRole
from tests.test_products import _create


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _guest(token: str) -> dict[str, str]:
    return {"X-Cart-Token": token}


async def test_add_to_cart_uses_the_server_price(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    product = await _create(client, auth_headers, price=15000, quantity=4)
    added = await client.post(
        "/api/v1/cart/items",
        headers=auth_headers,
        json={"product_id": product["id"], "quantity": 2, "unit_price": 1},
    )
    assert added.status_code == 422

    added = await client.post(
        "/api/v1/cart/items",
        json={"product_id": product["id"], "quantity": 2},
    )
    assert added.status_code == 200, added.text
    body = added.json()
    assert body["anonymous"] is True
    token = body["cart_token"]
    assert token
    assert body["item_count"] == 2
    # 2 units get the default 0.25% quantity tier on the line: 30000 - 75 = 29925.
    assert body["items"][0]["unit_price"] == 15000
    assert body["items"][0]["line_total"] == 29925
    assert body["subtotal"] == 29925
    assert body["shipping"] == 0
    assert body["total"] == 29925

    again = await client.post(
        "/api/v1/cart/items",
        headers=_guest(token),
        json={"product_id": product["id"], "quantity": 1},
    )
    assert again.status_code == 200
    assert again.json()["items"][0]["quantity"] == 3


async def test_anonymous_cart_stays_private(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    product = await _create(client, auth_headers, title="Guest gown", price=500, quantity=5)
    added = await client.post(
        "/api/v1/cart/items",
        json={"product_id": product["id"], "quantity": 2},
    )
    assert added.status_code == 200, added.text
    body = added.json()
    token = body["cart_token"]
    assert body["anonymous"] is True
    assert token
    assert body["items"][0]["quantity"] == 2
    assert "guest_token" not in added.text

    stranger = await client.get("/api/v1/cart", headers=_guest("b" * 32))
    assert stranger.status_code == 200
    assert stranger.json()["items"] == []
    assert stranger.json()["id"] is None

    mine = await client.get("/api/v1/cart", headers=_guest(token))
    assert mine.json()["id"] == body["id"]
    assert mine.json()["items"][0]["quantity"] == 2

    stolen = await client.delete(
        f"/api/v1/cart/items/{body['items'][0]['id']}",
        headers=_guest("c" * 32),
    )
    assert stolen.status_code == 404


async def test_an_admin_token_does_not_claim_the_shopper_cart(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    product = await _create(client, auth_headers, title="Merge gown", price=800, quantity=5)
    added = await client.post(
        "/api/v1/cart/items",
        json={"product_id": product["id"], "quantity": 2},
    )
    token = added.json()["cart_token"]
    claimed = await client.get("/api/v1/cart", headers={**auth_headers, **_guest(token)})
    assert claimed.status_code == 200, claimed.text
    body = claimed.json()
    assert body["anonymous"] is True
    assert body["cart_token"] == token
    assert body["items"][0]["quantity"] == 2

    staff = await client.get("/api/v1/cart", headers=auth_headers)
    assert staff.json()["items"] == []

    still = await client.get("/api/v1/cart", headers=_guest(token))
    assert still.json()["items"][0]["quantity"] == 2


async def test_dashboard_lists_logged_in_and_anonymous_carts(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    gown = await _create(client, auth_headers, title="Listed gown", price=1000, quantity=5)
    lamp = await _create(client, auth_headers, title="Listed lamp", price=400, quantity=5)

    owner = await db_session.scalar(select(User).where(User.email == "admin@implesia.com"))
    assert owner is not None
    owned = Cart(user_id=owner.id)
    owned.items.append(CartItem(product_id=uuid.UUID(gown["id"]), quantity=1, selection=[]))
    db_session.add(owned)
    await db_session.commit()
    guest_cart = await client.post(
        "/api/v1/cart/items",
        json={"product_id": lamp["id"], "quantity": 3},
    )
    assert guest_cart.status_code == 200, guest_cart.text

    listed = await client.get("/api/v1/admin/carts", headers=auth_headers)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    kinds = {item["owner"]["kind"] for item in body["items"]}
    assert {"user", "guest"} <= kinds
    guest = next(item for item in body["items"] if item["owner"]["kind"] == "guest")
    assert guest["owner"]["email"] is None
    assert guest["items"][0]["title"] == "Listed lamp"
    assert guest["items"][0]["quantity"] == 3
    assert "cart_token" not in listed.text
    assert body["metrics"]["guest_carts"] >= 1
    assert body["metrics"]["user_carts"] >= 1

    detail = await client.get(f"/api/v1/admin/carts/{guest['id']}", headers=auth_headers)
    assert detail.status_code == 200
    assert detail.json()["items"][0]["quantity"] == 3

    hidden = await client.get(
        "/api/v1/admin/carts",
        headers=auth_headers,
        params={"q": "Listed lamp", "owner": "guest"},
    )
    assert [item["id"] for item in hidden.json()["items"]] == [guest["id"]]

    anonymous = await client.get("/api/v1/admin/carts")
    assert anonymous.status_code == 401


async def _register_customer(client: AsyncClient, phone: str) -> dict[str, str]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Checkout Tester",
            "phone": phone,
            "email": f"cust_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def test_authenticated_customer_cart_persists_across_merge_and_checkout_quote(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    """Logged-in customer adds item, merges empty guest cart, and reloads cart/checkout quote."""
    product = await _create(client, auth_headers, title="Checkout Dress", price=1200, quantity=10)
    customer_headers = await _register_customer(client, "01700001234")

    added = await client.post(
        "/api/v1/cart/items",
        headers=customer_headers,
        json={"product_id": product["id"], "quantity": 2},
    )
    assert added.status_code == 200, added.text
    body = added.json()
    assert body["anonymous"] is False
    assert body["cart_token"] is None
    assert body["item_count"] == 2

    # Create a real guest cart and empty it so we have a valid token for an empty guest cart.
    guest_add = await client.post(
        "/api/v1/cart/items",
        json={"product_id": product["id"], "quantity": 1},
    )
    empty_guest_token = guest_add.json()["cart_token"]
    cleared = await client.delete("/api/v1/cart", headers=_guest(empty_guest_token))
    assert cleared.status_code == 200
    assert cleared.json()["items"] == []

    # Merging empty string, unknown token, or an empty guest cart must NEVER clear server cart.
    for candidate in ("", "z" * 32, empty_guest_token):
        merged = await client.post(
            "/api/v1/customer/cart/merge",
            headers=customer_headers,
            json={"guest_token": candidate},
        )
        assert merged.status_code == 200, merged.text
        assert merged.json()["item_count"] == 2
        assert len(merged.json()["items"]) == 1

    # Reloading cart and checkout quote with customer auth (and no X-Cart-Token) sees the item.
    reloaded = await client.get("/api/v1/cart", headers=customer_headers)
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["item_count"] == 2

    quoted = await client.post(
        "/api/v1/orders/quote",
        headers=customer_headers,
        json={"source": "cart", "district": "Dhaka", "area": "Mirpur"},
    )
    assert quoted.status_code == 200, quoted.text
    quote_body = quoted.json()
    assert quote_body["item_count"] == 2
    assert len(quote_body["items"]) == 1
    assert quote_body["items"][0]["product_id"] == product["id"]

    # Placing order from cart works for the authenticated customer and clears their server cart.
    placed = await client.post(
        "/api/v1/orders",
        headers={**customer_headers, "Idempotency-Key": f"cust-cart-{uuid.uuid4().hex}"},
        json={
            "source": "cart",
            "customer_name": "Checkout Tester",
            "phone": "01700001234",
            "email": "cust_01700001234@example.com",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 12, Road 4",
            "notes": "",
            "payment_method": "cod",
        },
    )
    assert placed.status_code == 201, placed.text
    assert len(placed.json()["items"]) == 1

    after = await client.get("/api/v1/cart", headers=customer_headers)
    assert after.status_code == 200
    assert after.json()["items"] == []


async def test_customer_cart_merge_combines_guest_items_without_losing_server_cart(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    prod_a = await _create(client, auth_headers, title="Server Item A", price=500, quantity=10)
    prod_b = await _create(client, auth_headers, title="Guest Item B", price=700, quantity=10)
    customer_headers = await _register_customer(client, "01700005678")

    res_a = await client.post(
        "/api/v1/cart/items",
        headers=customer_headers,
        json={"product_id": prod_a["id"], "quantity": 1},
    )
    assert res_a.status_code == 200, res_a.text

    guest_1 = await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_b["id"], "quantity": 2},
    )
    guest_token = guest_1.json()["cart_token"]
    guest_2 = await client.post(
        "/api/v1/cart/items",
        headers=_guest(guest_token),
        json={"product_id": prod_a["id"], "quantity": 1},
    )
    assert guest_2.status_code == 200, guest_2.text

    merged = await client.post(
        "/api/v1/customer/cart/merge",
        headers=customer_headers,
        json={"guest_token": guest_token},
    )
    assert merged.status_code == 200, merged.text
    by_prod = {item["product_id"]: item["quantity"] for item in merged.json()["items"]}
    assert by_prod == {prod_a["id"]: 2, prod_b["id"]: 2}

    quoted = await client.post(
        "/api/v1/orders/quote",
        headers=customer_headers,
        json={"source": "cart", "district": "Dhaka", "area": "Dhanmondi"},
    )
    assert quoted.status_code == 200, quoted.text
    assert quoted.json()["item_count"] == 4


async def test_invalid_or_expired_bearer_token_falls_back_to_guest_on_cart_and_orders(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    """An invalid or expired Bearer token on /cart and /orders* must fall back to guest, not 401."""
    product = await _create(
        client, auth_headers, title="Guest Fallback Item", price=900, quantity=5
    )
    guest_added = await client.post(
        "/api/v1/cart/items",
        json={"product_id": product["id"], "quantity": 2},
    )
    assert guest_added.status_code == 200
    guest_token = guest_added.json()["cart_token"]

    bad_headers = {"Authorization": "Bearer expired.or.invalid.jwt", "X-Cart-Token": guest_token}

    cart_res = await client.get("/api/v1/cart", headers=bad_headers)
    assert cart_res.status_code == 200, cart_res.text
    assert cart_res.json()["anonymous"] is True
    assert cart_res.json()["item_count"] == 2

    quote_res = await client.post(
        "/api/v1/orders/quote",
        headers=bad_headers,
        json={"source": "cart", "district": "Dhaka", "area": "Mirpur"},
    )
    assert quote_res.status_code == 200, quote_res.text
    assert quote_res.json()["item_count"] == 2

    order_res = await client.post(
        "/api/v1/orders",
        headers={**bad_headers, "Idempotency-Key": f"bad-tok-{uuid.uuid4().hex}"},
        json={
            "source": "cart",
            "customer_name": "Guest Buyer",
            "phone": "01700009911",
            "email": "guest_fallback@example.com",
            "district": "Dhaka",
            "area": "Mirpur",
            "address": "House 1, Road 2",
            "notes": "",
            "payment_method": "cod",
        },
    )
    assert order_res.status_code == 201, order_res.text
    assert len(order_res.json()["items"]) == 1


async def test_dropshipper_bearer_token_uses_server_cart(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    """Approved dropshipper tokens resolve to their authenticated server cart."""
    product = await _create(client, auth_headers, title="Partner Cart Item", price=1100, quantity=6)
    headers = await _register_customer(client, "01700007788")

    user = (
        await db_session.execute(select(User).where(User.email == "cust_01700007788@example.com"))
    ).scalar_one()
    user.role = UserRole.DROPSHIPPER
    await db_session.commit()

    added = await client.post(
        "/api/v1/cart/items",
        headers=headers,
        json={"product_id": product["id"], "quantity": 3},
    )
    assert added.status_code == 200, added.text
    assert added.json()["anonymous"] is False
    assert added.json()["cart_token"] is None
    assert added.json()["item_count"] == 3

    reloaded = await client.get("/api/v1/cart", headers=headers)
    assert reloaded.status_code == 200
    assert reloaded.json()["anonymous"] is False
    assert reloaded.json()["item_count"] == 3


async def test_staff_bearer_token_with_guest_token_stays_on_guest_cart(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    """Staff tokens must NOT attach to a server user cart; they stay on the guest X-Cart-Token."""
    product = await _create(
        client, auth_headers, title="Staff Guest Cart Item", price=650, quantity=5
    )
    guest_add = await client.post(
        "/api/v1/cart/items",
        json={"product_id": product["id"], "quantity": 1},
    )
    assert guest_add.status_code == 200
    guest_token = guest_add.json()["cart_token"]

    staff_plus_guest = {**auth_headers, "X-Cart-Token": guest_token}
    read = await client.get("/api/v1/cart", headers=staff_plus_guest)
    assert read.status_code == 200, read.text
    assert read.json()["anonymous"] is True
    assert read.json()["cart_token"] == guest_token
    assert read.json()["item_count"] == 1

    quoted = await client.post(
        "/api/v1/orders/quote",
        headers=staff_plus_guest,
        json={"source": "cart", "district": "Dhaka", "area": "Banani"},
    )
    assert quoted.status_code == 200, quoted.text
    assert quoted.json()["item_count"] == 1
