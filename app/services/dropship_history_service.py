"""Central append-only history service for dropshipper subscription periods & account events."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import (
    AccountEventActorType,
    AccountEventType,
    BillingCycle,
    DropshipperAccountEvent,
    DropshipperPlan,
    DropshipperSubscriptionPeriod,
    SubscriptionPeriodMethod,
    SubscriptionPeriodStatus,
)
from app.models.user import User

_SENSITIVE_KEY_FRAGMENTS = (
    "secret",
    "token",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "private_key",
    "nid",
    "authorization",
    "cookie",
)


def sanitize_event_metadata(data: dict[str, Any] | None) -> dict[str, Any]:
    """Strip any secret/token/NID keys recursively before persisting event metadata."""
    if not data:
        return {}

    def _clean(value: Any) -> Any:
        if isinstance(value, dict):
            cleaned: dict[str, Any] = {}
            for k, v in value.items():
                key_str = str(k).strip()
                key_lower = key_str.lower()
                if any(frag in key_lower for frag in _SENSITIVE_KEY_FRAGMENTS):
                    continue
                cleaned[key_str] = _clean(v)
            return cleaned
        if isinstance(value, list):
            return [_clean(item) for item in value[:50]]
        if isinstance(value, uuid.UUID):
            return str(value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        return str(value)

    result = _clean(data)
    return result if isinstance(result, dict) else {}


async def record_account_event(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID,
    event_type: AccountEventType | str,
    actor_type: AccountEventActorType | str = AccountEventActorType.SYSTEM,
    actor_user_id: uuid.UUID | None = None,
    occurred_at: datetime | None = None,
    plan_id: uuid.UUID | None = None,
    amount: int | None = None,
    method: str | None = None,
    reference: str | None = None,
    status: str | None = None,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> DropshipperAccountEvent:
    """Append one auditable event to ``dropshipper_account_events``."""
    et = event_type.value if isinstance(event_type, AccountEventType) else str(event_type)
    at = actor_type.value if isinstance(actor_type, AccountEventActorType) else str(actor_type)
    if at not in ("partner", "admin", "system"):
        at = AccountEventActorType.SYSTEM.value

    event = DropshipperAccountEvent(
        dropshipper_id=dropshipper_id,
        event_type=et[:64],
        actor_type=at,
        actor_user_id=actor_user_id,
        occurred_at=occurred_at or datetime.now(UTC),
        plan_id=plan_id,
        amount=amount,
        method=method[:32] if method else None,
        reference=reference[:160] if reference else None,
        status=status[:32] if status else None,
        reason=reason[:500] if reason else None,
        event_metadata=sanitize_event_metadata(metadata),
    )
    db.add(event)
    await db.flush()
    return event


async def record_subscription_period(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID,
    plan_id: uuid.UUID,
    billing_cycle: BillingCycle | str,
    period_start: datetime,
    period_end: datetime | None,
    amount: int,
    payment_method: SubscriptionPeriodMethod | str,
    payment_reference: str | None = None,
    status: SubscriptionPeriodStatus | str = SubscriptionPeriodStatus.ACTIVE,
    approved_by: uuid.UUID | None = None,
    reason: str | None = None,
    created_at: datetime | None = None,
) -> DropshipperSubscriptionPeriod:
    """Append one immutable period row to ``dropshipper_subscription_periods``."""
    bc = billing_cycle.value if isinstance(billing_cycle, BillingCycle) else str(billing_cycle)
    if bc not in ("monthly", "yearly"):
        bc = BillingCycle.MONTHLY.value

    pm = (
        payment_method.value
        if isinstance(payment_method, SubscriptionPeriodMethod)
        else str(payment_method)
    )
    st = status.value if isinstance(status, SubscriptionPeriodStatus) else str(status)

    period = DropshipperSubscriptionPeriod(
        dropshipper_id=dropshipper_id,
        plan_id=plan_id,
        billing_cycle=bc,
        period_start=period_start,
        period_end=period_end,
        amount=max(0, int(amount)),
        payment_method=pm[:32],
        payment_reference=payment_reference[:160] if payment_reference else None,
        status=st[:24],
        approved_by=approved_by,
        reason=reason[:500] if reason else None,
        created_at=created_at or datetime.now(UTC),
    )
    db.add(period)
    await db.flush()
    return period


async def get_partner_history(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID,
    event_type: str | None = None,
    limit_periods: int = 100,
    limit_events: int = 200,
) -> tuple[
    list[DropshipperSubscriptionPeriod],
    list[DropshipperAccountEvent],
    dict[uuid.UUID, DropshipperPlan],
    dict[uuid.UUID, User],
]:
    """Return subscription periods and account timeline events with hydrated plan & actor maps."""
    period_rows = list(
        (
            await db.scalars(
                select(DropshipperSubscriptionPeriod)
                .where(DropshipperSubscriptionPeriod.dropshipper_id == dropshipper_id)
                .order_by(
                    DropshipperSubscriptionPeriod.period_start.desc(),
                    DropshipperSubscriptionPeriod.created_at.desc(),
                    DropshipperSubscriptionPeriod.id.desc(),
                )
                .limit(max(1, min(limit_periods, 500)))
            )
        ).all()
    )

    event_stmt = select(DropshipperAccountEvent).where(
        DropshipperAccountEvent.dropshipper_id == dropshipper_id
    )
    if event_type and event_type.strip():
        event_stmt = event_stmt.where(DropshipperAccountEvent.event_type == event_type.strip())
    event_rows = list(
        (
            await db.scalars(
                event_stmt.order_by(DropshipperAccountEvent.occurred_at.desc()).limit(
                    max(1, min(limit_events, 500))
                )
            )
        ).all()
    )

    plan_ids: set[uuid.UUID] = {p.plan_id for p in period_rows}
    plan_ids.update(e.plan_id for e in event_rows if e.plan_id is not None)

    actor_ids: set[uuid.UUID] = {p.approved_by for p in period_rows if p.approved_by is not None}
    actor_ids.update(e.actor_user_id for e in event_rows if e.actor_user_id is not None)

    plans_by_id: dict[uuid.UUID, DropshipperPlan] = {}
    if plan_ids:
        plans = (
            await db.scalars(select(DropshipperPlan).where(DropshipperPlan.id.in_(plan_ids)))
        ).all()
        plans_by_id = {p.id: p for p in plans}

    users_by_id: dict[uuid.UUID, User] = {}
    if actor_ids:
        users = (await db.scalars(select(User).where(User.id.in_(actor_ids)))).all()
        users_by_id = {u.id: u for u in users}

    return period_rows, event_rows, plans_by_id, users_by_id
