"""Tests for Phase 12 (Template Phase 5): Pages, custom page plan gating, links, contact inbox."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.user import User, UserRole
from scripts.migrate_storefront_pages_and_links import (
    convert_legacy_hash_link,
    plain_text_to_verbatim_html,
)
from tests.conftest import TEST_PASSWORD


def test_legacy_hash_link_conversion_and_verbatim_html() -> None:
    assert convert_legacy_hash_link("#about") == {
        "kind": "page_ref",
        "value": "/about",
        "label": "",
    }
    assert convert_legacy_hash_link("#returns") == {
        "kind": "page_ref",
        "value": "/policies",
        "label": "",
    }
    assert convert_legacy_hash_link("https://example.com") is None
    assert plain_text_to_verbatim_html("Line 1\nLine 2") == "<p>Line 1</p><p>Line 2</p>"


@pytest.mark.asyncio
async def test_phase12_link_targets_custom_page_gating_and_contact_inbox(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    uid = uuid.uuid4().hex[:6]
    email = f"p12-{uid}@example.com"
    slug = f"p12-shop-{uid}"

    user = User(
        email=email,
        full_name="Phase12 Partner",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_name="Phase12 Shop",
        shop_slug=slug,
        shop_phone="01700000122",
        available_balance=0,
    )
    db_session.add(profile)
    await db_session.flush()

    db_session.add(
        DropshipperStore(
            dropshipper_id=user.id,
            profile_id=profile.id,
            slug=slug,
            is_published=True,
            brand_config={"shop_name": "Phase12 Shop", "phone": "01700000122"},
        )
    )
    await db_session.commit()

    r_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert r_login.status_code == 200
    hdr = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

    # 1. Link targets include Track Order and Warranty Claim system pages
    r_targets = await client.get("/api/v1/dropshipper/store/builder/link-targets", headers=hdr)
    assert r_targets.status_code == 200
    paths = {t["value"] for t in r_targets.json()}
    assert "/order-status" in paths
    assert "/warranty-claim" in paths
    assert "/" in paths

    # 2. Custom page creation is blocked on non-Business plan (403)
    r_custom = await client.post(
        "/api/v1/dropshipper/store/builder/pages",
        headers=hdr,
        json={"slug": "eid-offers", "title": "Eid Offers"},
    )
    assert r_custom.status_code == 403

    # 3. Public contact form submits inquiry -> appears in partner inbox -> mark read
    r_contact = await client.post(
        f"/api/v1/public/stores/{slug}/contact",
        json={
            "sender_name": "Hasan",
            "sender_phone": "01755555555",
            "message": "Do you deliver to Sylhet?",
        },
    )
    assert r_contact.status_code == 201
    inq_id = r_contact.json()["id"]

    r_inbox = await client.get("/api/v1/dropshipper/store/inquiries", headers=hdr)
    assert r_inbox.status_code == 200
    assert len(r_inbox.json()) == 1
    assert r_inbox.json()[0]["id"] == inq_id
    assert r_inbox.json()[0]["is_read"] is False

    r_read = await client.patch(
        f"/api/v1/dropshipper/store/inquiries/{inq_id}/read", headers=hdr
    )
    assert r_read.status_code == 200
    assert r_read.json()["is_read"] is True
