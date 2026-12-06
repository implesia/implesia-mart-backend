"""Tests for Phase 11 (Template Phase 4): Editor optimistic concurrency & version restore."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.user import User, UserRole
from tests.conftest import TEST_PASSWORD


@pytest.mark.asyncio
async def test_editor_draft_optimistic_concurrency_conflict(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    uid = uuid.uuid4().hex[:6]
    email = f"p11-{uid}@example.com"
    slug = f"p11-shop-{uid}"

    user = User(
        email=email,
        full_name="Phase11 Partner",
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
        shop_name="Phase11 Shop",
        shop_slug=slug,
        shop_phone="01700000111",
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
            brand_config={"shop_name": "Phase11 Shop", "phone": "01700000111"},
        )
    )
    await db_session.commit()

    r_login = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert r_login.status_code == 200
    hdr = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

    r_draft = await client.get("/api/v1/dropshipper/store/builder/draft", headers=hdr)
    assert r_draft.status_code == 200
    updated_at = r_draft.json()["updated_at"]

    # Stale timestamp -> 409 Conflict
    stale = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    r_conflict = await client.put(
        "/api/v1/dropshipper/store/builder/draft",
        headers=hdr,
        json={"note": "stale write", "expected_updated_at": stale},
    )
    assert r_conflict.status_code == 409

    # Fresh timestamp -> 200 OK
    r_ok = await client.put(
        "/api/v1/dropshipper/store/builder/draft",
        headers=hdr,
        json={"note": "fresh write", "expected_updated_at": updated_at},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["note"] == "fresh write"
