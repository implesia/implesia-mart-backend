"""Tests for dropshipper realtime approval, admin chat role classification, and copy-slug regen."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.communication import Conversation, ConversationStatus, ConversationType, Message
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.product import Product, ProductSlugRedirect
from app.models.user import User, UserRole
from app.services.realtime_hub import user_channel
from tests.test_products import _create


async def _register_user(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    phone: str,
    role: str = UserRole.CUSTOMER.value,
) -> tuple[User, dict[str, str]]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": f"User {phone[-4:]}",
            "phone": phone,
            "email": f"u_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    user = (
        await db_session.execute(select(User).where(User.email == f"u_{phone}@example.com"))
    ).scalar_one()
    if role != UserRole.CUSTOMER.value:
        user.role = role
        await db_session.commit()
        await db_session.refresh(user)
    return user, {"Authorization": f"Bearer {token}"}


async def test_partner_approve_and_reject_publish_realtime_status_event(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    user_a, _ = await _register_user(client, db_session, phone="01715000001")
    profile_a = DropshipperProfile(
        user_id=user_a.id,
        shop_name="Realtime Approve Shop",
        shop_slug="realtime-approve-shop",
        shop_phone="01715000001",
        status=DropshipperStatus.PENDING.value,
    )
    user_b, _ = await _register_user(client, db_session, phone="01715000002")
    profile_b = DropshipperProfile(
        user_id=user_b.id,
        shop_name="Realtime Reject Shop",
        shop_slug="realtime-reject-shop",
        shop_phone="01715000002",
        status=DropshipperStatus.PENDING.value,
    )
    db_session.add_all([profile_a, profile_b])
    await db_session.commit()

    with patch(
        "app.services.dropshipping_service.realtime_hub.publish", new_callable=AsyncMock
    ) as pub:
        app_res = await client.post(
            f"/api/v1/admin/dropshipping/partners/{profile_a.id}/approve",
            headers=auth_headers,
        )
        assert app_res.status_code == 200, app_res.text
        assert app_res.json()["status"] == "approved"
        status_calls = [c for c in pub.await_args_list if c.args[1] == "dropshipper.status_changed"]
        assert len(status_calls) == 1
        assert status_calls[0].args[0] == user_channel(user_a.id)
        assert status_calls[0].args[2]["status"] == "approved"

        rej_res = await client.post(
            f"/api/v1/admin/dropshipping/partners/{profile_b.id}/reject",
            headers=auth_headers,
            json={"reason": "Blurry NID photo"},
        )
        assert rej_res.status_code == 200, rej_res.text
        assert rej_res.json()["status"] == "rejected"
        status_calls = [c for c in pub.await_args_list if c.args[1] == "dropshipper.status_changed"]
        assert len(status_calls) == 2
        assert status_calls[1].args[0] == user_channel(user_b.id)
        assert status_calls[1].args[2]["status"] == "rejected"
        assert status_calls[1].args[2]["rejection_reason"] == "Blurry NID photo"


async def test_admin_chat_classifies_dropshipper_role_threads_under_dropshipper_channel(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    ds_user = User(
        full_name="Partner Role User",
        email="ds-chat-role@example.com",
        phone="01715000010",
        password_hash=hash_password("Password123!"),
        role=UserRole.DROPSHIPPER.value,
        is_active=True,
    )
    cust_user = User(
        full_name="Normal Customer",
        email="cust-chat-role@example.com",
        phone="01715000011",
        password_hash=hash_password("Password123!"),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add_all([ds_user, cust_user])
    await db_session.flush()

    # Legacy customer_support conversation opened by a dropshipper-role user (dropshipper_id=None)
    ds_conv = Conversation(
        type=ConversationType.CUSTOMER_SUPPORT.value,
        customer_id=ds_user.id,
        dropshipper_id=None,
        subject="Need wholesale help",
        status=ConversationStatus.OPEN.value,
    )
    cust_conv = Conversation(
        type=ConversationType.CUSTOMER_SUPPORT.value,
        customer_id=cust_user.id,
        dropshipper_id=None,
        subject="Order question",
        status=ConversationStatus.OPEN.value,
    )
    db_session.add_all([ds_conv, cust_conv])
    await db_session.flush()

    db_session.add_all(
        [
            Message(
                conversation_id=ds_conv.id,
                sender_id=ds_user.id,
                sender_role="customer",
                body="Hi from dropshipper",
                is_internal_note=False,
            ),
            Message(
                conversation_id=cust_conv.id,
                sender_id=cust_user.id,
                sender_role="customer",
                body="Hi from customer",
                is_internal_note=False,
            ),
        ]
    )
    await db_session.commit()

    # Admin summary counts the dropshipper-role thread under dropshipper, not customer
    summary_res = await client.get("/api/v1/admin/communication/summary", headers=auth_headers)
    assert summary_res.status_code == 200, summary_res.text
    by_channel = summary_res.json()["by_channel"]
    assert by_channel["dropshipper"]["open_count"] >= 1
    assert by_channel["dropshipper"]["unread_conversations"] >= 1

    # channel_group=dropshipper includes ds_conv and excludes cust_conv
    ds_list = await client.get(
        "/api/v1/admin/communication/conversations",
        headers=auth_headers,
        params={"channel_group": "dropshipper"},
    )
    assert ds_list.status_code == 200, ds_list.text
    ds_ids = {item["id"] for item in ds_list.json()["items"]}
    assert str(ds_conv.id) in ds_ids
    assert str(cust_conv.id) not in ds_ids

    # channel_group=customer includes cust_conv and excludes ds_conv
    cust_list = await client.get(
        "/api/v1/admin/communication/conversations",
        headers=auth_headers,
        params={"channel_group": "customer"},
    )
    assert cust_list.status_code == 200, cust_list.text
    cust_ids = {item["id"] for item in cust_list.json()["items"]}
    assert str(cust_conv.id) in cust_ids
    assert str(ds_conv.id) not in cust_ids


async def test_duplicated_product_regenerates_unique_slug_on_rename_with_redirect(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    source = await _create(
        client,
        auth_headers,
        title="Vision Room Heater Easy 2000W Black White",
        price=2500,
        quantity=5,
    )
    dup_res = await client.post(
        f"/api/v1/admin/products/{source['id']}/duplicate",
        headers=auth_headers,
    )
    assert dup_res.status_code == 201, dup_res.text
    dup = dup_res.json()
    old_copy_slug = dup["slug"]
    assert old_copy_slug.endswith("-copy")

    # Admin renames the duplicated product (leaving old -copy slug in form or omitting it)
    import json

    upd_res = await client.patch(
        f"/api/v1/admin/products/{dup['id']}",
        headers=auth_headers,
        data={
            "payload": json.dumps(
                {
                    "title": "Prestige Electric Kettle 1.5L",
                    "slug": old_copy_slug,
                    "published": True,
                }
            )
        },
    )
    assert upd_res.status_code == 200, upd_res.text
    updated = upd_res.json()
    assert updated["slug"] == "prestige-electric-kettle-1-5l"
    assert updated["slug"] != old_copy_slug

    # Redirect from old -copy slug is stored in product_slug_redirects
    redir = await db_session.get(ProductSlugRedirect, old_copy_slug)
    assert redir is not None
    assert str(redir.product_id) == dup["id"]

    # Public product lookup by old -copy slug resolves to the renamed product
    pub_old = await client.get(f"/api/v1/products/by-slug/{old_copy_slug}")
    assert pub_old.status_code == 200, pub_old.text
    assert pub_old.json()["slug"] == "prestige-electric-kettle-1-5l"

    # A second duplicated product renamed to the exact same title gets a unique slug (-2)
    dup2_res = await client.post(
        f"/api/v1/admin/products/{source['id']}/duplicate",
        headers=auth_headers,
    )
    assert dup2_res.status_code == 201
    dup2 = dup2_res.json()
    upd2_res = await client.patch(
        f"/api/v1/admin/products/{dup2['id']}",
        headers=auth_headers,
        data={"payload": json.dumps({"title": "Prestige Electric Kettle 1.5L"})},
    )
    assert upd2_res.status_code == 200, upd2_res.text
    assert upd2_res.json()["slug"] == "prestige-electric-kettle-1-5l-2"
    prod2 = await db_session.get(Product, uuid.UUID(dup2["id"]))
    assert prod2 is not None
    assert prod2.slug == "prestige-electric-kettle-1-5l-2"
