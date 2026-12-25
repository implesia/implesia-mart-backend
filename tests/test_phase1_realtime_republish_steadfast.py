"""Phase 1 regression tests:
- Dropshipper apply -> admin realtime WebSocket event on STAFF_DROPSHIPPING_CHANNEL
- Dropshipper support message -> admin realtime WebSocket event + push/fallback dispatch
- Storefront unpublish -> re-publish via both /store/publish and /store/builder/publish
- Business plan seed copy excludes disallowed 'Own Courier API' / 'নিজস্ব কুরিয়ার API'
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
)
from app.models.user import User, UserRole
from app.services.dropship_subscription_service import _DEFAULT_PLANS
from app.services.realtime_hub import (
    STAFF_COMMUNICATION_CHANNEL,
    STAFF_DROPSHIPPING_CHANNEL,
)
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
            "full_name": f"Phase1 User {phone[-4:]}",
            "phone": phone,
            "email": f"p1_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    user = (
        await db_session.execute(select(User).where(User.email == f"p1_{phone}@example.com"))
    ).scalar_one()
    if role != UserRole.CUSTOMER.value:
        user.role = role
        await db_session.commit()
        await db_session.refresh(user)
    return user, {"Authorization": f"Bearer {token}"}


async def test_dropshipper_apply_publishes_admin_realtime_event(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, headers = await _register_user(client, db_session, phone="01716000001")
    from tests.helpers_kyc import upload_test_nid_tokens

    nid_tokens = await upload_test_nid_tokens(client, headers)

    with patch(
        "app.services.dropship_notification_service.realtime_hub.publish",
        new_callable=AsyncMock,
    ) as pub:
        res = await client.post(
            "/api/v1/dropshipper/apply",
            headers=headers,
            json={
                "shop_name": "Phase1 Realtime Shop",
                "shop_phone": "01716000001",
                "shop_address": "Dhaka",
                "nid_number": "1234567890",
                **nid_tokens,
                "payout_method": "bkash",
                "payout_account_number": "01716000001",
                "policy_accepted": True,
                "payout_account_name": "Phase1 Owner",
            },
        )
        assert res.status_code == 201, res.text
        alerts = [
            c
            for c in pub.await_args_list
            if c.args[0] == STAFF_DROPSHIPPING_CHANNEL and c.args[1] == "dropshipping.alert"
        ]
        assert len(alerts) == 1
        payload = alerts[0].args[2]
        assert payload["event_type"] == "application_submitted"
        assert "Phase1 Realtime Shop" in payload["title"]
        assert payload["url"].startswith("/admin/dropshipping/partners/")


async def test_dropshipper_support_message_notifies_admin_realtime_and_fallback(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user, headers = await _register_user(
        client, db_session, phone="01716000002", role=UserRole.DROPSHIPPER.value
    )
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="Partner Msg Shop",
        shop_slug="partner-msg-shop",
        shop_phone="01716000002",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.commit()

    with (
        patch(
            "app.services.communication_service.realtime_hub.publish",
            new_callable=AsyncMock,
        ) as pub,
        patch(
            "app.services.telegram_notify.schedule_unanswered_chat_fallback",
        ) as tg_fallback,
    ):
        res = await client.post(
            "/api/v1/customer/conversations",
            headers=headers,
            json={
                "type": "dropshipper_support",
                "subject": "Partner Support",
                "initial_message": "Hello admin, need help with payout",
            },
        )
        assert res.status_code == 201, res.text
        staff_msgs = [
            c
            for c in pub.await_args_list
            if c.args[0] == STAFF_COMMUNICATION_CHANNEL and c.args[1] == "message.created"
        ]
        assert len(staff_msgs) == 1
        assert staff_msgs[0].args[2]["sender_role"] == "dropshipper"
        assert staff_msgs[0].args[2]["conversation_type"] == "dropshipper_support"
        assert tg_fallback.called


async def test_storefront_unpublish_then_republish_via_builder_and_store(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    from app.models.product import Product

    created = await _create(client, auth_headers, title="Phase1 Republish Kettle")
    product_id = uuid.UUID(str(created["id"]))
    prod = await db_session.get(Product, product_id)
    assert prod is not None
    prod.published = True
    prod.allow_dropshipping = True
    prod.dropship_price = 1200
    await db_session.flush()
    user, partner_headers = await _register_user(
        client, db_session, phone="01716000003", role=UserRole.DROPSHIPPER.value
    )
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="Republish Test Shop",
        shop_slug="republish-test-shop",
        shop_phone="01716000003",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug="republish-test-shop",
        is_published=True,
        brand_config={"shop_name": "Republish Test Shop", "phone": "01716000003"},
    )
    db_session.add(store)
    await db_session.flush()

    db_session.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=product_id,
            selling_price=1800,
            is_active=True,
        )
    )
    await db_session.commit()

    store_id = store.id

    # 1. Initially live
    live_res = await client.get("/api/v1/public/stores/republish-test-shop")
    assert live_res.status_code == 200, live_res.text

    # 2. Unpublish -> public storefront returns 404
    unpub_res = await client.post("/api/v1/dropshipper/store/unpublish", headers=partner_headers)
    assert unpub_res.status_code == 200, unpub_res.text
    assert unpub_res.json()["is_published"] is False

    down_res = await client.get("/api/v1/public/stores/republish-test-shop")
    assert down_res.status_code == 404

    # 3. Re-publish via Builder (/store/builder/publish) -> sets is_published=True & revalidates
    with patch("app.services.storefront_revalidation.mark_store_changed") as mark_changed:
        bpub_res = await client.post(
            "/api/v1/dropshipper/store/builder/publish",
            headers=partner_headers,
            json={"note": "Re-publish from customize"},
        )
        assert bpub_res.status_code == 200, bpub_res.text
        assert mark_changed.called

    db_session.expire_all()
    refreshed = await db_session.get(DropshipperStore, store_id)
    assert refreshed is not None
    assert refreshed.is_published is True
    assert refreshed.published_at is not None

    re_live_res = await client.get("/api/v1/public/stores/republish-test-shop")
    assert re_live_res.status_code == 200, re_live_res.text

    # 4. Unpublish again, then re-publish via /store/publish
    unpub2 = await client.post("/api/v1/dropshipper/store/unpublish", headers=partner_headers)
    assert unpub2.status_code == 200
    assert (await client.get("/api/v1/public/stores/republish-test-shop")).status_code == 404

    with patch("app.services.storefront_revalidation.mark_store_changed") as mark_changed2:
        spub_res = await client.post("/api/v1/dropshipper/store/publish", headers=partner_headers)
        assert spub_res.status_code == 200, spub_res.text
        assert spub_res.json()["is_published"] is True
        assert mark_changed2.called

    assert (await client.get("/api/v1/public/stores/republish-test-shop")).status_code == 200


def test_default_plans_do_not_advertise_own_courier_api() -> None:
    for plan in _DEFAULT_PLANS:
        desc_en = str(plan.get("description") or "").lower()
        desc_bn = str(plan.get("description_bn") or "")
        assert "own courier api" not in desc_en
        assert "নিজস্ব কুরিয়ার api" not in desc_bn.lower()
