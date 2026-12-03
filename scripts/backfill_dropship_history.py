"""Idempotent backfill script for dropshipper_subscription_periods & dropshipper_account_events.

Defaults to --dry-run (reads and counts only, never writes). Pass --apply to persist.
Never modifies or deletes any existing rows.

Usage:
    uv run python scripts/backfill_dropship_history.py
    uv run python scripts/backfill_dropship_history.py --apply
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db.session import SessionLocal  # noqa: E402
from app.models.dropshipper_store import DropshipperStore  # noqa: E402
from app.models.dropshipper_subscription import (  # noqa: E402
    AccountEventActorType,
    AccountEventType,
    DropshipperAccountEvent,
    DropshipperPlanPaymentRequest,
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
    PlanPaymentStatus,
    SubscriptionPeriodMethod,
    SubscriptionPeriodStatus,
)
from app.models.dropshipping import (  # noqa: E402
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTopupRequest,
    DropshipperWalletTransaction,
    PayoutRequestStatus,
    TopupRequestStatus,
    WalletEntryType,
)
from app.services import dropship_history_service  # noqa: E402


async def backfill_dropship_history(db: AsyncSession, *, apply: bool = False) -> dict[str, int]:
    """Build append-only subscription periods and account events from historical tables.

    Idempotent: checks existing reference/event pairs before inserting so running multiple
    times never creates duplicate rows. Never updates or deletes existing data.
    """
    existing_period_refs: set[tuple[str, str]] = set()
    for p in (await db.scalars(select(DropshipperSubscriptionPeriod))).all():
        if p.payment_reference:
            existing_period_refs.add((str(p.dropshipper_id), p.payment_reference))

    existing_event_keys: set[tuple[str, str, str]] = set()
    for e in (await db.scalars(select(DropshipperAccountEvent))).all():
        ref = e.reference or ""
        existing_event_keys.add((str(e.dropshipper_id), e.event_type, ref))

    periods_to_create = 0
    events_to_create = 0

    # 1. Profile lifecycle timestamps (submitted / approved / rejected / suspended)
    profiles = (await db.scalars(select(DropshipperProfile))).all()
    for prof in profiles:
        uid = str(prof.user_id)
        sub_ref = f"backfill:profile:{prof.id}:submitted"
        if (uid, AccountEventType.APPLICATION_SUBMITTED.value, sub_ref) not in existing_event_keys:
            events_to_create += 1
            existing_event_keys.add((uid, AccountEventType.APPLICATION_SUBMITTED.value, sub_ref))
            if apply:
                await dropship_history_service.record_account_event(
                    db,
                    dropshipper_id=prof.user_id,
                    event_type=AccountEventType.APPLICATION_SUBMITTED,
                    actor_type=AccountEventActorType.PARTNER,
                    actor_user_id=prof.user_id,
                    occurred_at=prof.created_at,
                    reference=sub_ref,
                    status=DropshipperStatus.PENDING.value,
                    metadata={"backfilled": True, "shop_name": prof.shop_name},
                )

        if prof.approved_at is not None:
            app_ref = f"backfill:profile:{prof.id}:approved"
            if (
                uid,
                AccountEventType.APPLICATION_APPROVED.value,
                app_ref,
            ) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.APPLICATION_APPROVED.value, app_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=prof.user_id,
                        event_type=AccountEventType.APPLICATION_APPROVED,
                        actor_type=AccountEventActorType.ADMIN,
                        actor_user_id=prof.approved_by,
                        occurred_at=prof.approved_at,
                        reference=app_ref,
                        status=DropshipperStatus.APPROVED.value,
                        metadata={"backfilled": True, "shop_name": prof.shop_name},
                    )
        elif prof.status == DropshipperStatus.REJECTED.value:
            rej_ref = f"backfill:profile:{prof.id}:rejected"
            if (
                uid,
                AccountEventType.APPLICATION_REJECTED.value,
                rej_ref,
            ) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.APPLICATION_REJECTED.value, rej_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=prof.user_id,
                        event_type=AccountEventType.APPLICATION_REJECTED,
                        actor_type=AccountEventActorType.ADMIN,
                        occurred_at=prof.updated_at,
                        reference=rej_ref,
                        status=DropshipperStatus.REJECTED.value,
                        reason=prof.rejection_reason,
                        metadata={"backfilled": True},
                    )

        if prof.status == DropshipperStatus.SUSPENDED.value:
            sus_ref = f"backfill:profile:{prof.id}:suspended"
            if (uid, AccountEventType.ACCOUNT_SUSPENDED.value, sus_ref) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.ACCOUNT_SUSPENDED.value, sus_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=prof.user_id,
                        event_type=AccountEventType.ACCOUNT_SUSPENDED,
                        actor_type=AccountEventActorType.ADMIN,
                        occurred_at=prof.updated_at,
                        reference=sus_ref,
                        status=DropshipperStatus.SUSPENDED.value,
                        reason=prof.rejection_reason,
                        metadata={"backfilled": True},
                    )

    # 2. Published stores
    stores = (await db.scalars(select(DropshipperStore))).all()
    for st in stores:
        if st.published_at is not None:
            uid = str(st.dropshipper_id)
            pub_ref = f"backfill:store:{st.id}:published"
            if (uid, AccountEventType.STORE_PUBLISHED.value, pub_ref) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.STORE_PUBLISHED.value, pub_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=st.dropshipper_id,
                        event_type=AccountEventType.STORE_PUBLISHED,
                        actor_type=AccountEventActorType.PARTNER,
                        actor_user_id=st.dropshipper_id,
                        occurred_at=st.published_at,
                        reference=pub_ref,
                        status="published",
                        metadata={"backfilled": True, "slug": st.slug},
                    )

    # 3. Manual plan payment requests -> periods (approved) & events
    plan_reqs = (await db.scalars(select(DropshipperPlanPaymentRequest))).all()
    for req in plan_reqs:
        uid = str(req.dropshipper_id)
        sub_ref = f"backfill:plan_pay:{req.id}:submitted"
        if (uid, AccountEventType.PLAN_PAYMENT_SUBMITTED.value, sub_ref) not in existing_event_keys:
            events_to_create += 1
            existing_event_keys.add((uid, AccountEventType.PLAN_PAYMENT_SUBMITTED.value, sub_ref))
            if apply:
                await dropship_history_service.record_account_event(
                    db,
                    dropshipper_id=req.dropshipper_id,
                    event_type=AccountEventType.PLAN_PAYMENT_SUBMITTED,
                    actor_type=AccountEventActorType.PARTNER,
                    actor_user_id=req.dropshipper_id,
                    occurred_at=req.created_at,
                    plan_id=req.plan_id,
                    amount=req.amount,
                    method=req.payment_method,
                    reference=sub_ref,
                    status=PlanPaymentStatus.PENDING.value,
                    metadata={"backfilled": True, "transaction_id": req.transaction_id},
                )

        if req.status == PlanPaymentStatus.APPROVED.value:
            period_ref = f"backfill:plan_pay:{req.id}"
            if (uid, period_ref) not in existing_period_refs:
                periods_to_create += 1
                existing_period_refs.add((uid, period_ref))
                if apply:
                    await dropship_history_service.record_subscription_period(
                        db,
                        dropshipper_id=req.dropshipper_id,
                        plan_id=req.plan_id,
                        billing_cycle=req.billing_cycle,
                        period_start=req.processed_at or req.created_at,
                        period_end=None,
                        amount=req.amount,
                        payment_method=req.payment_method,
                        payment_reference=period_ref,
                        status=SubscriptionPeriodStatus.COMPLETED,
                        approved_by=req.processed_by,
                        reason=req.admin_note or "Backfilled from plan payment request",
                        created_at=req.processed_at or req.created_at,
                    )
            app_ref = f"backfill:plan_pay:{req.id}:approved"
            if (
                uid,
                AccountEventType.PLAN_PAYMENT_APPROVED.value,
                app_ref,
            ) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add(
                    (uid, AccountEventType.PLAN_PAYMENT_APPROVED.value, app_ref)
                )
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=req.dropshipper_id,
                        event_type=AccountEventType.PLAN_PAYMENT_APPROVED,
                        actor_type=AccountEventActorType.ADMIN,
                        actor_user_id=req.processed_by,
                        occurred_at=req.processed_at or req.created_at,
                        plan_id=req.plan_id,
                        amount=req.amount,
                        method=req.payment_method,
                        reference=app_ref,
                        status=PlanPaymentStatus.APPROVED.value,
                        reason=req.admin_note or None,
                        metadata={"backfilled": True, "transaction_id": req.transaction_id},
                    )
        elif req.status == PlanPaymentStatus.REJECTED.value:
            rej_ref = f"backfill:plan_pay:{req.id}:rejected"
            if (
                uid,
                AccountEventType.PLAN_PAYMENT_REJECTED.value,
                rej_ref,
            ) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add(
                    (uid, AccountEventType.PLAN_PAYMENT_REJECTED.value, rej_ref)
                )
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=req.dropshipper_id,
                        event_type=AccountEventType.PLAN_PAYMENT_REJECTED,
                        actor_type=AccountEventActorType.ADMIN,
                        actor_user_id=req.processed_by,
                        occurred_at=req.processed_at or req.created_at,
                        plan_id=req.plan_id,
                        amount=req.amount,
                        method=req.payment_method,
                        reference=rej_ref,
                        status=PlanPaymentStatus.REJECTED.value,
                        reason=req.admin_note or None,
                        metadata={"backfilled": True, "transaction_id": req.transaction_id},
                    )

    # 4. Current subscriptions without a matching period yet
    subs = (await db.scalars(select(DropshipperSubscription))).all()
    for sub in subs:
        uid = str(sub.dropshipper_id)
        period_ref = f"backfill:sub:{sub.id}"
        if (uid, period_ref) not in existing_period_refs and sub.current_period_start is not None:
            periods_to_create += 1
            existing_period_refs.add((uid, period_ref))
            if apply:
                await dropship_history_service.record_subscription_period(
                    db,
                    dropshipper_id=sub.dropshipper_id,
                    plan_id=sub.plan_id,
                    billing_cycle=sub.billing_cycle,
                    period_start=sub.current_period_start,
                    period_end=sub.current_period_end,
                    amount=0,
                    payment_method=SubscriptionPeriodMethod.WALLET,
                    payment_reference=period_ref,
                    status=(
                        SubscriptionPeriodStatus.ACTIVE
                        if sub.status == "active"
                        else SubscriptionPeriodStatus.COMPLETED
                    ),
                    reason="Backfilled from current subscription pointer",
                    created_at=sub.created_at,
                )

    # 5. Wallet subscription payment transactions
    wallet_sub_txs = (
        await db.scalars(
            select(DropshipperWalletTransaction).where(
                DropshipperWalletTransaction.entry_type
                == WalletEntryType.SUBSCRIPTION_PAYMENT.value
            )
        )
    ).all()
    for tx in wallet_sub_txs:
        uid = str(tx.dropshipper_id)
        tx_ref = f"backfill:wallet_sub:{tx.id}"
        if (uid, AccountEventType.PLAN_PURCHASED.value, tx_ref) not in existing_event_keys:
            events_to_create += 1
            existing_event_keys.add((uid, AccountEventType.PLAN_PURCHASED.value, tx_ref))
            if apply:
                await dropship_history_service.record_account_event(
                    db,
                    dropshipper_id=tx.dropshipper_id,
                    event_type=AccountEventType.PLAN_PURCHASED,
                    actor_type=AccountEventActorType.PARTNER,
                    actor_user_id=tx.created_by or tx.dropshipper_id,
                    occurred_at=tx.created_at,
                    amount=abs(tx.amount),
                    method=SubscriptionPeriodMethod.WALLET.value,
                    reference=tx_ref,
                    status="paid",
                    reason=tx.note or None,
                    metadata={"backfilled": True, "wallet_tx_id": str(tx.id)},
                )

    # 6. Payout requests
    payouts = (await db.scalars(select(DropshipperPayoutRequest))).all()
    for po in payouts:
        uid = str(po.dropshipper_id)
        req_ref = f"backfill:payout:{po.id}:requested"
        if (uid, AccountEventType.PAYOUT_REQUESTED.value, req_ref) not in existing_event_keys:
            events_to_create += 1
            existing_event_keys.add((uid, AccountEventType.PAYOUT_REQUESTED.value, req_ref))
            if apply:
                await dropship_history_service.record_account_event(
                    db,
                    dropshipper_id=po.dropshipper_id,
                    event_type=AccountEventType.PAYOUT_REQUESTED,
                    actor_type=AccountEventActorType.PARTNER,
                    actor_user_id=po.dropshipper_id,
                    occurred_at=po.created_at,
                    amount=po.amount,
                    method=po.payout_method,
                    reference=req_ref,
                    status=PayoutRequestStatus.PENDING.value,
                    metadata={"backfilled": True, "payout_id": str(po.id)},
                )
        if po.status == PayoutRequestStatus.PAID.value:
            paid_ref = f"backfill:payout:{po.id}:paid"
            if (uid, AccountEventType.PAYOUT_PAID.value, paid_ref) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.PAYOUT_PAID.value, paid_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=po.dropshipper_id,
                        event_type=AccountEventType.PAYOUT_PAID,
                        actor_type=AccountEventActorType.ADMIN,
                        actor_user_id=po.processed_by,
                        occurred_at=po.processed_at or po.updated_at,
                        amount=po.amount,
                        method=po.payout_method,
                        reference=paid_ref,
                        status=PayoutRequestStatus.PAID.value,
                        reason=po.admin_note or None,
                        metadata={"backfilled": True, "payout_id": str(po.id)},
                    )
        elif po.status == PayoutRequestStatus.REJECTED.value:
            rej_ref = f"backfill:payout:{po.id}:rejected"
            if (uid, AccountEventType.PAYOUT_REJECTED.value, rej_ref) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.PAYOUT_REJECTED.value, rej_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=po.dropshipper_id,
                        event_type=AccountEventType.PAYOUT_REJECTED,
                        actor_type=AccountEventActorType.ADMIN,
                        actor_user_id=po.processed_by,
                        occurred_at=po.processed_at or po.updated_at,
                        amount=po.amount,
                        method=po.payout_method,
                        reference=rej_ref,
                        status=PayoutRequestStatus.REJECTED.value,
                        reason=po.admin_note or None,
                        metadata={"backfilled": True, "payout_id": str(po.id)},
                    )

    # 7. Top-up requests
    topups = (await db.scalars(select(DropshipperTopupRequest))).all()
    for tu in topups:
        uid = str(tu.dropshipper_id)
        sub_ref = f"backfill:topup:{tu.id}:submitted"
        if (uid, AccountEventType.TOPUP_SUBMITTED.value, sub_ref) not in existing_event_keys:
            events_to_create += 1
            existing_event_keys.add((uid, AccountEventType.TOPUP_SUBMITTED.value, sub_ref))
            if apply:
                await dropship_history_service.record_account_event(
                    db,
                    dropshipper_id=tu.dropshipper_id,
                    event_type=AccountEventType.TOPUP_SUBMITTED,
                    actor_type=AccountEventActorType.PARTNER,
                    actor_user_id=tu.dropshipper_id,
                    occurred_at=tu.created_at,
                    amount=tu.amount,
                    method=tu.payment_method,
                    reference=sub_ref,
                    status=TopupRequestStatus.PENDING.value,
                    metadata={"backfilled": True, "topup_id": str(tu.id)},
                )
        if tu.status == TopupRequestStatus.APPROVED.value:
            app_ref = f"backfill:topup:{tu.id}:approved"
            if (uid, AccountEventType.TOPUP_APPROVED.value, app_ref) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.TOPUP_APPROVED.value, app_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=tu.dropshipper_id,
                        event_type=AccountEventType.TOPUP_APPROVED,
                        actor_type=AccountEventActorType.ADMIN,
                        actor_user_id=tu.processed_by,
                        occurred_at=tu.processed_at or tu.updated_at,
                        amount=tu.amount,
                        method=tu.payment_method,
                        reference=app_ref,
                        status=TopupRequestStatus.APPROVED.value,
                        reason=tu.admin_note or None,
                        metadata={"backfilled": True, "topup_id": str(tu.id)},
                    )
        elif tu.status == TopupRequestStatus.REJECTED.value:
            rej_ref = f"backfill:topup:{tu.id}:rejected"
            if (uid, AccountEventType.TOPUP_REJECTED.value, rej_ref) not in existing_event_keys:
                events_to_create += 1
                existing_event_keys.add((uid, AccountEventType.TOPUP_REJECTED.value, rej_ref))
                if apply:
                    await dropship_history_service.record_account_event(
                        db,
                        dropshipper_id=tu.dropshipper_id,
                        event_type=AccountEventType.TOPUP_REJECTED,
                        actor_type=AccountEventActorType.ADMIN,
                        actor_user_id=tu.processed_by,
                        occurred_at=tu.processed_at or tu.updated_at,
                        amount=tu.amount,
                        method=tu.payment_method,
                        reference=rej_ref,
                        status=TopupRequestStatus.REJECTED.value,
                        reason=tu.admin_note or None,
                        metadata={"backfilled": True, "topup_id": str(tu.id)},
                    )

    if apply:
        await db.commit()

    return {
        "periods_to_create": periods_to_create,
        "events_to_create": events_to_create,
        "applied": 1 if apply else 0,
    }


async def _main(apply: bool) -> None:
    async with SessionLocal() as db:
        summary = await backfill_dropship_history(db, apply=apply)
    mode = "APPLY" if apply else "DRY-RUN"
    print(
        f"[{mode}] subscription_periods={summary['periods_to_create']}, "
        f"account_events={summary['events_to_create']}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Backfill dropshipper subscription & account history."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist backfilled rows (default is --dry-run).",
    )
    args = parser.parse_args()
    asyncio.run(_main(apply=args.apply))
