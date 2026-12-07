"""QA Fix Phase 1 — Money and payments integrity tests (A-01, A-02, A-16, B-01, A-15)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    DropshippingSettings,
    WalletEntryType,
)
from app.models.user import User, UserRole
from app.schemas.user import UserCreate
from app.services import dropship_subscription_service, user_service
from tests.conftest import TEST_PASSWORD


async def _seed_partner(
    db: AsyncSession,
    client: AsyncClient,
    *,
    email: str,
    phone: str = "01700000001",
    available_balance: int = 5000,
) -> tuple[User, DropshipperProfile, dict[str, str]]:
    ds = await db.scalar(select(DropshippingSettings).limit(1))
    if ds is None:
        ds = DropshippingSettings(
            enabled=True,
            launch_free_mode=False,
            platform_fee_percent=5,
            packaging_fee_flat=20,
            negative_wallet_limit=-500,
            rto_fixed_fee=120,
            payout_unlock_days=3,
            min_withdrawal_amount=500,
        )
        db.add(ds)
    else:
        ds.enabled = True
        ds.launch_free_mode = False
    await db.flush()

    await dropship_subscription_service.ensure_default_plans(db)

    user = await user_service.create_user(
        db,
        UserCreate(
            email=email,
            full_name="QA Partner",
            password=TEST_PASSWORD,
            role=UserRole.DROPSHIPPER,
        ),
    )
    user.phone = phone
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name=f"QA Shop {uuid.uuid4().hex[:6]}",
        shop_slug=f"qa-shop-{uuid.uuid4().hex[:8]}",
        shop_phone=phone,
        payout_method="bkash",
        payout_account_number=phone,
        status=DropshipperStatus.APPROVED.value,
        available_balance=available_balance,
    )
    db.add(profile)
    await db.commit()

    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    return user, profile, headers


async def _get_plan(db: AsyncSession, slug: str) -> DropshipperPlan:
    plan = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == slug))
    assert plan is not None
    return plan


@pytest.mark.asyncio
async def test_a01_early_renewal_extends_existing_period_end(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, _profile, headers = await _seed_partner(
        db_session, client, email="a01-renew@example.com", available_balance=5000
    )
    growth = await _get_plan(db_session, "growth")
    now = datetime.now(UTC)
    existing_end = now + timedelta(days=10)
    db_session.add(
        DropshipperSubscription(
            dropshipper_id=user.id,
            plan_id=growth.id,
            billing_cycle="monthly",
            status=SubscriptionStatus.ACTIVE.value,
            auto_renew=True,
            current_period_start=now - timedelta(days=20),
            current_period_end=existing_end,
            grace_ends_at=existing_end + timedelta(days=3),
        )
    )
    await db_session.commit()

    res = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": f"renew-{uuid.uuid4().hex}"},
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert res.status_code == 200, res.text
    sub = await db_session.scalar(
        select(DropshipperSubscription).where(DropshipperSubscription.dropshipper_id == user.id)
    )
    assert sub is not None and sub.current_period_end is not None
    new_end = (
        sub.current_period_end.replace(tzinfo=UTC)
        if sub.current_period_end.tzinfo is None
        else sub.current_period_end
    )
    expected_end = existing_end + timedelta(days=30)
    assert abs((new_end - expected_end).total_seconds()) < 5


@pytest.mark.asyncio
async def test_a01_wallet_subscribe_idempotency_key_deduplicates(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, _profile, headers = await _seed_partner(
        db_session, client, email="a01-idem@example.com", available_balance=5000
    )
    growth = await _get_plan(db_session, "growth")
    idem_key = f"click-{uuid.uuid4().hex}"

    r1 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": idem_key},
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r1.status_code == 200, r1.text

    r2 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers={**headers, "Idempotency-Key": idem_key},
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r2.status_code == 200, r2.text

    debit_count = int(
        await db_session.scalar(
            select(func.count(DropshipperWalletTransaction.id)).where(
                DropshipperWalletTransaction.dropshipper_id == user.id,
                DropshipperWalletTransaction.entry_type
                == WalletEntryType.SUBSCRIPTION_PAYMENT.value,
            )
        )
        or 0
    )
    period_count = int(
        await db_session.scalar(
            select(func.count(DropshipperSubscriptionPeriod.id)).where(
                DropshipperSubscriptionPeriod.dropshipper_id == user.id,
            )
        )
        or 0
    )
    assert debit_count == 1
    assert period_count == 1
    profile = await db_session.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    assert profile is not None
    assert profile.available_balance == 5000 - growth.monthly_price


@pytest.mark.asyncio
async def test_a01_wallet_subscribe_without_header_blocks_repeat_within_60s(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    user, _profile, headers = await _seed_partner(
        db_session, client, email="a01-nohdr@example.com", available_balance=5000
    )
    user_id = user.id
    growth = await _get_plan(db_session, "growth")

    r1 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers=headers,
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r1.status_code == 200, r1.text

    r2 = await client.post(
        "/api/v1/dropshipper/billing/subscribe-wallet",
        headers=headers,
        json={"plan_id": str(growth.id), "billing_cycle": "monthly", "auto_renew": True},
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["error"]["code"] == "duplicate_subscription_attempt"

    debit_count = int(
        await db_session.scalar(
            select(func.count(DropshipperWalletTransaction.id)).where(
                DropshipperWalletTransaction.dropshipper_id == user_id,
                DropshipperWalletTransaction.entry_type
                == WalletEntryType.SUBSCRIPTION_PAYMENT.value,
            )
        )
        or 0
    )
    assert debit_count == 1
