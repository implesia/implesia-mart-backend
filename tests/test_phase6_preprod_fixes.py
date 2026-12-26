from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import (
    AccountEventActorType,
    DropshipperAccountEvent,
    DropshipperPlan,
    DropshipperSubscriptionPeriod,
    SubscriptionPeriodStatus,
)
from app.models.user import UserRole
from app.schemas.user import UserCreate
from app.services import (
    admin_dropshipper_console_service,
    dropship_subscription_service,
    user_service,
)
from tests.conftest import TEST_PASSWORD


def _load_migration_0172():
    path = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "0172_backfill_superseded_subscription_periods.py"
    )
    spec = spec_from_file_location("mig_0172", path)
    assert spec is not None and spec.loader is not None
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio
async def test_migration_0172_backfills_duplicate_active_periods_idempotently(
    db_session: AsyncSession,
) -> None:
    migration = _load_migration_0172()
    await dropship_subscription_service.ensure_default_plans(db_session)
    plans = {
        p.slug: p
        for p in (await db_session.scalars(select(DropshipperPlan))).all()
    }
    growth = plans["growth"]
    business = plans["business"]

    u1 = await user_service.create_user(
        db_session,
        UserCreate(
            email="partner-backfill-1@example.com",
            full_name="Partner One",
            password=TEST_PASSWORD,
            role=UserRole.CUSTOMER,
        ),
    )
    u2 = await user_service.create_user(
        db_session,
        UserCreate(
            email="partner-backfill-2@example.com",
            full_name="Partner Two",
            password=TEST_PASSWORD,
            role=UserRole.CUSTOMER,
        ),
    )

    now = datetime.now(UTC)
    older_growth = DropshipperSubscriptionPeriod(
        dropshipper_id=u1.id,
        plan_id=growth.id,
        billing_cycle="monthly",
        period_start=now - timedelta(days=15),
        period_end=now + timedelta(days=15),
        amount=499,
        payment_method="bkash",
        status=SubscriptionPeriodStatus.ACTIVE.value,
        created_at=now - timedelta(days=15),
    )
    newer_business = DropshipperSubscriptionPeriod(
        dropshipper_id=u1.id,
        plan_id=business.id,
        billing_cycle="monthly",
        period_start=now - timedelta(days=2),
        period_end=now + timedelta(days=28),
        amount=1499,
        payment_method="wallet",
        status=SubscriptionPeriodStatus.ACTIVE.value,
        created_at=now - timedelta(days=2),
    )
    single_active = DropshipperSubscriptionPeriod(
        dropshipper_id=u2.id,
        plan_id=growth.id,
        billing_cycle="monthly",
        period_start=now - timedelta(days=5),
        period_end=now + timedelta(days=25),
        amount=499,
        payment_method="bkash",
        status=SubscriptionPeriodStatus.ACTIVE.value,
        created_at=now - timedelta(days=5),
    )
    db_session.add_all([older_growth, newer_business, single_active])
    await db_session.commit()

    # Run backfill SQL twice to prove idempotency
    await db_session.execute(sa.text(migration.BACKFILL_SUPERSEDED_SQL))
    await db_session.commit()
    await db_session.execute(sa.text(migration.BACKFILL_SUPERSEDED_SQL))
    await db_session.commit()

    await db_session.refresh(older_growth)
    await db_session.refresh(newer_business)
    await db_session.refresh(single_active)

    assert older_growth.status == SubscriptionPeriodStatus.SUPERSEDED.value
    assert newer_business.status == SubscriptionPeriodStatus.ACTIVE.value
    assert single_active.status == SubscriptionPeriodStatus.ACTIVE.value


@pytest.mark.asyncio
async def test_admin_activity_log_formats_bkash_properly(
    db_session: AsyncSession,
) -> None:
    u = await user_service.create_user(
        db_session,
        UserCreate(
            email="partner-bkash-log@example.com",
            full_name="Partner bKash",
            password=TEST_PASSWORD,
            role=UserRole.CUSTOMER,
        ),
    )
    ev = DropshipperAccountEvent(
        dropshipper_id=u.id,
        event_type="payout_paid",
        actor_type=AccountEventActorType.ADMIN.value,
        amount=2500,
        method="bkash",
        occurred_at=datetime.now(UTC),
    )
    db_session.add(ev)
    await db_session.commit()

    events = await admin_dropshipper_console_service._collect_events(
        db_session, dropshipper_id=u.id
    )
    assert len(events) == 1
    assert "via bKash" in events[0].summary
    assert "via bkash" not in events[0].summary
