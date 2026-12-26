from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.product import ProductVariant
from app.models.user import User, UserRole
from app.schemas.user import UserCreate
from app.services import user_service
from tests.conftest import TEST_PASSWORD
from tests.test_products import _create as create_test_product


async def _create_customer_and_headers(
    db_session: AsyncSession,
    client: AsyncClient,
    *,
    email: str = "customer1@example.com",
    phone: str = "01711112222",
    full_name: str = "Test Customer",
) -> tuple[User, dict[str, str]]:
    user = await user_service.create_user(
        db_session,
        UserCreate(
            email=email,
            full_name=full_name,
            password=TEST_PASSWORD,
            role=UserRole.CUSTOMER,
        ),
    )
    user.phone = phone
    await db_session.commit()
    await db_session.refresh(user)
    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_customer_wishlist_crud_dedupe_toggle_check(
    db_session: AsyncSession,
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    # Unauthenticated access should be 401.
    unauth = await client.get("/api/v1/customer/wishlist")
    assert unauth.status_code == 401

    _user, headers = await _create_customer_and_headers(db_session, client)
    p1 = await create_test_product(client, auth_headers, price=1200, quantity=10)
    p2 = await create_test_product(client, auth_headers, price=850, quantity=10)
    v1 = ProductVariant(
        product_id=uuid.UUID(p1["id"]),
        options={"color": "black"},
        option_key="color=black",
        sku=f"sku-{uuid.uuid4().hex[:8]}",
        price=1300,
        quantity=5,
        is_active=True,
    )
    db_session.add(v1)
    await db_session.commit()
    await db_session.refresh(v1)

    # Add product without variant
    r1 = await client.post(
        "/api/v1/customer/wishlist",
        json={"product_id": p1["id"]},
        headers=headers,
    )
    assert r1.status_code == 201, r1.text
    item1_id = r1.json()["id"]

    # Adding same product without variant is idempotent (no duplicate)
    r1_dup = await client.post(
        "/api/v1/customer/wishlist",
        json={"product_id": p1["id"]},
        headers=headers,
    )
    assert r1_dup.status_code == 201
    assert r1_dup.json()["id"] == item1_id

    # Adding same product WITH variant creates distinct wishlist entry
    r1_var = await client.post(
        "/api/v1/customer/wishlist",
        json={"product_id": p1["id"], "variant_id": str(v1.id)},
        headers=headers,
    )
    assert r1_var.status_code == 201, r1_var.text
    assert r1_var.json()["id"] != item1_id
    assert r1_var.json()["price"] == 1300

    # List should have 2 items
    lst = await client.get("/api/v1/customer/wishlist", headers=headers)
    assert lst.status_code == 200
    assert lst.json()["count"] == 2

    # Bulk check
    chk = await client.post(
        "/api/v1/customer/wishlist/check",
        json={"product_ids": [p1["id"], p2["id"]]},
        headers=headers,
    )
    assert chk.status_code == 200
    assert chk.json()["wishlisted_product_ids"] == [p1["id"]]
    assert chk.json()["count"] == 2

    # Toggle p2 on, then off
    t_on = await client.post(
        "/api/v1/customer/wishlist/toggle",
        json={"product_id": p2["id"]},
        headers=headers,
    )
    assert t_on.status_code == 200
    assert t_on.json()["wishlisted"] is True
    assert t_on.json()["count"] == 3

    t_off = await client.post(
        "/api/v1/customer/wishlist/toggle",
        json={"product_id": p2["id"]},
        headers=headers,
    )
    assert t_off.status_code == 200
    assert t_off.json()["wishlisted"] is False
    assert t_off.json()["count"] == 2

    # Remove by item id
    rem = await client.delete(f"/api/v1/customer/wishlist/{item1_id}", headers=headers)
    assert rem.status_code == 204
    lst2 = await client.get("/api/v1/customer/wishlist", headers=headers)
    assert lst2.json()["count"] == 1


@pytest.mark.asyncio
async def test_customer_wallet_admin_adjust_checkout_and_refund(
    db_session: AsyncSession,
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    customer, cust_headers = await _create_customer_and_headers(
        db_session,
        client,
        email="wallet-user@example.com",
        phone="01755556666",
        full_name="Wallet User",
    )
    product = await create_test_product(client, auth_headers, price=1000, quantity=20)

    # Initial wallet is zero
    w0 = await client.get("/api/v1/customer/wallet", headers=cust_headers)
    assert w0.status_code == 200
    assert w0.json()["balance"] == 0
    assert w0.json()["transactions"]["total"] == 0

    # Admin credit 500 BDT with reason
    adj_credit = await client.post(
        f"/api/v1/admin/customers/{customer.id}/wallet/adjust",
        json={"direction": "credit", "amount": 500, "reason": "Goodwill store credit"},
        headers=auth_headers,
    )
    assert adj_credit.status_code == 200, adj_credit.text
    assert adj_credit.json()["balance"] == 500
    first_tx = adj_credit.json()["transactions"]["items"][0]
    assert first_tx["entry_type"] == "admin_adjustment"
    assert first_tx["amount"] == 500
    assert first_tx["actor_name"] != ""

    # Admin debit > balance must be rejected (never negative)
    adj_over = await client.post(
        f"/api/v1/admin/customers/{customer.id}/wallet/adjust",
        json={"direction": "debit", "amount": 900, "reason": "Too large debit"},
        headers=auth_headers,
    )
    assert adj_over.status_code == 422

    # Admin lookup by phone works
    by_phone = await client.get(
        "/api/v1/admin/customers/wallet/by-phone",
        params={"phone": "01755556666"},
        headers=auth_headers,
    )
    assert by_phone.status_code == 200
    assert by_phone.json()["balance"] == 500
    assert by_phone.json()["user_id"] == str(customer.id)

    # Quote with use_wallet=True
    q_resp = await client.post(
        "/api/v1/orders/quote",
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            "delivery_zone": "inside",
            "district": "ঢাকা",
            "use_wallet": True,
        },
        headers=cust_headers,
    )
    assert q_resp.status_code == 200, q_resp.text
    q_data = q_resp.json()
    assert q_data["wallet_balance_available"] == 500
    assert q_data["wallet_amount_used"] == 500
    assert q_data["payable_total"] == q_data["total"] - 500

    # Place order with partial wallet payment
    ord_resp = await client.post(
        "/api/v1/orders",
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            "delivery_zone": "inside",
            "district": "ঢাকা",
            "customer_name": "Wallet User",
            "phone": "01755556666",
            "address": "House 10, Road 4, Dhanmondi, Dhaka",
            "payment_method": "cod",
            "use_wallet": True,
        },
        headers={**cust_headers, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert ord_resp.status_code == 201, ord_resp.text
    order = ord_resp.json()
    assert order["wallet_amount_used"] == 500
    assert order["due_amount"] == order["total"] - 500

    # Customer wallet balance is now 0 and ledger has 2 rows (admin_adjustment + order_payment)
    w1 = await client.get("/api/v1/customer/wallet", headers=cust_headers)
    assert w1.status_code == 200
    assert w1.json()["balance"] == 0
    assert w1.json()["transactions"]["total"] == 2
    pay_tx = next(
        t for t in w1.json()["transactions"]["items"] if t["entry_type"] == "order_payment"
    )
    assert pay_tx["amount"] == -500
    assert pay_tx["order_number"] == order["number"]

    # Admin cancels order -> wallet-paid portion refunded automatically
    cancel_resp = await client.patch(
        f"/api/v1/admin/orders/{order['id']}",
        json={"status": "cancelled"},
        headers=auth_headers,
    )
    assert cancel_resp.status_code == 200, cancel_resp.text

    w2 = await client.get("/api/v1/customer/wallet", headers=cust_headers)
    assert w2.status_code == 200
    assert w2.json()["balance"] == 500
    assert w2.json()["transactions"]["total"] == 3
    ref_tx = next(t for t in w2.json()["transactions"]["items"] if t["entry_type"] == "refund")
    assert ref_tx["amount"] == 500

    # Test full wallet payment: top up to 2000 BDT so wallet covers entire order
    adj_more = await client.post(
        f"/api/v1/admin/customers/{customer.id}/wallet/adjust",
        json={"direction": "credit", "amount": 1500, "reason": "Full wallet test"},
        headers=auth_headers,
    )
    assert adj_more.status_code == 200
    assert adj_more.json()["balance"] == 2000

    full_ord_resp = await client.post(
        "/api/v1/orders",
        json={
            "source": "direct",
            "items": [{"product_id": product["id"], "quantity": 1}],
            "delivery_zone": "inside",
            "district": "ঢাকা",
            "customer_name": "Wallet User",
            "phone": "01755556666",
            "address": "House 10, Road 4, Dhanmondi, Dhaka",
            "payment_method": "cod",
            "use_wallet": True,
        },
        headers={**cust_headers, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert full_ord_resp.status_code == 201, full_ord_resp.text
    full_order = full_ord_resp.json()
    assert full_order["wallet_amount_used"] == full_order["total"]
    assert full_order["due_amount"] == 0
    w3 = await client.get("/api/v1/customer/wallet", headers=cust_headers)
    assert w3.status_code == 200
    assert w3.json()["balance"] == 2000 - full_order["total"]
