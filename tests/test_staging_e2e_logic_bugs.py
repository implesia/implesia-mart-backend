"""Regression tests for staging E2E logic bugs:
1. Admin staff assignment excludes dropshipper/customer accounts.
2. Cart bulk discount applies zero discount below minimum tier threshold and matches exact rounding.
3. Support chat thread type & title are scoped by channel (customer_support vs dropshipper_support).
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.communication import Conversation, ConversationStatus, ConversationType
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.user import User, UserRole
from app.schemas.pricing import QuantityTier
from app.services import pricing_service


async def _create_customer_and_login(
    client: AsyncClient,
    phone: str,
    full_name: str = "Staging QA User",
) -> tuple[uuid.UUID, dict[str, str]]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": full_name,
            "phone": phone,
            "email": f"qa_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    profile_res = await client.get("/api/v1/customer/profile", headers=headers)
    assert profile_res.status_code == 200, profile_res.text
    return uuid.UUID(profile_res.json()["id"]), headers


async def test_staff_user_filter_excludes_dropshippers_and_customers(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    dropshipper = User(
        full_name="QA Test Dropshipper",
        email="qa-dropshipper-leak@example.com",
        phone="01711112222",
        password_hash=hash_password("Password123!"),
        role=UserRole.DROPSHIPPER.value,
        is_active=True,
    )
    customer = User(
        full_name="QA Regular Customer",
        email="qa-customer-leak@example.com",
        phone="01711113333",
        password_hash=hash_password("Password123!"),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add_all([dropshipper, customer])
    await db_session.commit()

    res = await client.get(
        "/api/v1/users",
        headers=auth_headers,
        params={"role": "staff", "is_active": "true", "page": 1, "page_size": 100},
    )
    assert res.status_code == 200, res.text
    items = res.json()["items"]
    returned_roles = {item["role"] for item in items}
    returned_emails = {item["email"] for item in items}
    assert UserRole.DROPSHIPPER.value not in returned_roles
    assert UserRole.CUSTOMER.value not in returned_roles
    assert "qa-dropshipper-leak@example.com" not in returned_emails
    assert "qa-customer-leak@example.com" not in returned_emails

    # Assigning a conversation directly to a dropshipper must also be refused (403).
    _, cust_headers = await _create_customer_and_login(client, "01711114444")
    conv_res = await client.post(
        "/api/v1/customer/conversations",
        headers=cust_headers,
        json={"type": "customer_support", "subject": "Need help"},
    )
    assert conv_res.status_code == 201, conv_res.text
    conv_id = conv_res.json()["id"]

    assign_res = await client.patch(
        f"/api/v1/admin/communication/conversations/{conv_id}",
        headers=auth_headers,
        json={"assigned_staff_id": str(dropshipper.id)},
    )
    assert assign_res.status_code == 403


def test_bulk_discount_respects_minimum_tier_threshold_and_rounding() -> None:
    # Custom tiers starting at 7: qty 2..6 must receive 0% discount.
    custom_tiers = (
        QuantityTier(min_quantity=7, extra_percent=Decimal("1.50")),
        QuantityTier(min_quantity=8, extra_percent=Decimal("2.00")),
    )
    rules = pricing_service.Rules(
        tiers=custom_tiers,
        max_percent=Decimal("90"),
        tiers_enabled=True,
    )
    for qty in (1, 2, 3, 6):
        below = pricing_service.price_line(
            regular=986,
            price=986,
            stored_base=0,
            quantity=qty,
            tiers=custom_tiers,
            rules=rules,
        )
        assert below.quantity_percent == Decimal("0.00")
        assert below.discount_amount == 0
        assert below.line_total == 986 * qty

    at_min = pricing_service.price_line(
        regular=986,
        price=986,
        stored_base=0,
        quantity=7,
        tiers=custom_tiers,
        rules=rules,
    )
    assert at_min.quantity_percent == Decimal("1.50")
    assert at_min.discount_amount > 0

    # Default tiers start at qty 2 (0.25%): qty 1 gets 0%, qty 2 on 986 gets -4 (1972 -> 1968).
    default_tiers = pricing_service.default_tiers()
    default_rules = pricing_service.Rules(
        tiers=default_tiers,
        max_percent=Decimal("90"),
        tiers_enabled=True,
    )
    one = pricing_service.price_line(
        regular=986,
        price=986,
        stored_base=0,
        quantity=1,
        tiers=default_tiers,
        rules=default_rules,
    )
    assert one.quantity_percent == Decimal("0.00")
    assert one.line_total == 986

    two = pricing_service.price_line(
        regular=986,
        price=986,
        stored_base=0,
        quantity=2,
        tiers=default_tiers,
        rules=default_rules,
    )
    assert two.quantity_percent == Decimal("0.25")
    assert two.line_total == 1968
    assert two.discount_amount == 4


async def test_support_chat_thread_scoped_by_channel_never_leaks_partner_label(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user_id, cust_headers = await _create_customer_and_login(
        client, "01711115555", full_name="Dual Role Shopper"
    )
    user = await db_session.scalar(select(User).where(User.id == user_id))
    assert user is not None

    # Grant the user an approved dropshipper profile.
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="QA Test Shop",
        shop_slug="qa-test-shop",
        shop_phone="01711115555",
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    # Also seed a legacy mis-tagged customer_support row carrying a Partner Support subject.
    legacy = Conversation(
        type=ConversationType.CUSTOMER_SUPPORT.value,
        customer_id=user.id,
        subject="QA Test Shop — Partner Support",
        status=ConversationStatus.OPEN.value,
    )
    db_session.add(legacy)
    await db_session.commit()

    # 1. Opening partner support creates a dedicated dropshipper_support thread.
    partner_res = await client.post(
        "/api/v1/customer/conversations",
        headers=cust_headers,
        json={
            "type": "dropshipper_support",
            "subject": "QA Test Shop — Partner Support",
        },
    )
    assert partner_res.status_code == 201, partner_res.text
    partner_conv = partner_res.json()
    assert partner_conv["type"] == "dropshipper_support"
    assert partner_conv["dropshipper_id"] == str(user.id)
    assert partner_conv["subject"] == "QA Test Shop — Partner Support"

    # 2. Regular customer support must NOT reuse partner thread or legacy Partner Support row.
    support_res = await client.post(
        "/api/v1/customer/conversations",
        headers=cust_headers,
        json={
            "type": "customer_support",
            "subject": "Live Storefront Support",
        },
    )
    assert support_res.status_code == 201, support_res.text
    support_conv = support_res.json()
    assert support_conv["type"] == "customer_support"
    assert support_conv["dropshipper_id"] is None
    assert support_conv["id"] != partner_conv["id"]
    assert support_conv["id"] != str(legacy.id)
    assert support_conv["subject"] == "Live Storefront Support"

    # 3. Filtering GET /api/v1/customer/conversations?type=dropshipper_support returns only partner.
    filtered_partner = await client.get(
        "/api/v1/customer/conversations",
        headers=cust_headers,
        params={"type": "dropshipper_support"},
    )
    assert filtered_partner.status_code == 200
    assert [c["id"] for c in filtered_partner.json()["items"]] == [partner_conv["id"]]

    # 4. Filtering ?type=customer_support excludes dropshipper_support and scopes total_unread.
    from datetime import UTC, datetime, timedelta

    from app.models.communication import Message

    db_session.add(
        Message(
            conversation_id=uuid.UUID(partner_conv["id"]),
            sender_role="staff",
            body="Partner-only unread update",
            is_internal_note=False,
            created_at=datetime.now(UTC) + timedelta(seconds=5),
        )
    )
    await db_session.commit()

    filtered_customer = await client.get(
        "/api/v1/customer/conversations",
        headers=cust_headers,
        params={"type": "customer_support"},
    )
    assert filtered_customer.status_code == 200
    cust_body = filtered_customer.json()
    cust_ids = {c["id"] for c in cust_body["items"]}
    assert support_conv["id"] in cust_ids
    assert partner_conv["id"] not in cust_ids
    assert cust_body["total_unread"] == 0

    partner_again = await client.get(
        "/api/v1/customer/conversations",
        headers=cust_headers,
        params={"type": "dropshipper_support"},
    )
    assert partner_again.status_code == 200
    assert partner_again.json()["total_unread"] == 1


async def test_dropshipper_support_forbidden_for_regular_rejected_and_suspended_users(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # Regular customer without a DropshipperProfile -> 403
    _, regular_headers = await _create_customer_and_login(
        client, "01711116661", full_name="Regular Customer"
    )
    res_regular = await client.post(
        "/api/v1/customer/conversations",
        headers=regular_headers,
        json={"type": "dropshipper_support", "subject": "Trying partner channel"},
    )
    assert res_regular.status_code == 403

    # Rejected dropshipper profile -> 403
    rejected_uid, rejected_headers = await _create_customer_and_login(
        client, "01711116662", full_name="Rejected Applicant"
    )
    db_session.add(
        DropshipperProfile(
            user_id=rejected_uid,
            shop_name="Rejected Shop",
            shop_slug="rejected-shop-test",
            shop_phone="01711116662",
            status=DropshipperStatus.REJECTED.value,
        )
    )
    await db_session.commit()

    res_rejected = await client.post(
        "/api/v1/customer/conversations",
        headers=rejected_headers,
        json={"type": "dropshipper_support", "subject": "Rejected partner"},
    )
    assert res_rejected.status_code == 403

    # Suspended dropshipper profile -> 403
    suspended_uid, suspended_headers = await _create_customer_and_login(
        client, "01711116663", full_name="Suspended Partner"
    )
    db_session.add(
        DropshipperProfile(
            user_id=suspended_uid,
            shop_name="Suspended Shop",
            shop_slug="suspended-shop-test",
            shop_phone="01711116663",
            status=DropshipperStatus.SUSPENDED.value,
        )
    )
    await db_session.commit()

    res_suspended = await client.post(
        "/api/v1/customer/conversations",
        headers=suspended_headers,
        json={"type": "dropshipper_support", "subject": "Suspended partner"},
    )
    assert res_suspended.status_code == 403
