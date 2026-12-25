"""Atomic double-entry wallet ledger, T+3 unlock, RTO deduction, payouts & top-ups."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.models.audit_event import AuditAction
from app.models.courier import CourierShipment
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipper_subscription import AccountEventActorType, AccountEventType
from app.models.dropshipping import (
    DropshipperPayoutAccountChangeRequest,
    DropshipperPayoutMethod,
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTier,
    DropshipperTopupRequest,
    DropshipperWalletTransaction,
    DropshippingSettings,
    PayoutMethod,
    PayoutRequestStatus,
    RtoChargeMode,
    TopupRequestStatus,
    WalletBucket,
    WalletEntryType,
)
from app.models.order import Order
from app.models.user import User
from app.schemas.common import page_count
from app.schemas.dropshipping import (
    AdminDropshipperPayoutListResponse,
    AdminDropshipperPayoutRead,
    AdminDropshipperTopupListResponse,
    AdminDropshipperTopupRead,
    AdminPayoutMarkPaidRequest,
    AdminPayoutRejectRequest,
    AdminPayoutRunDaySummary,
    AdminPayoutRunOverviewRead,
    AdminTopupApproveRequest,
    AdminTopupRejectRequest,
    AdminWalletAdjustRequest,
    DropshipperPayoutCreateRequest,
    DropshipperPayoutListResponse,
    DropshipperPayoutMethodCreate,
    DropshipperPayoutMethodListResponse,
    DropshipperPayoutMethodRead,
    DropshipperPayoutMethodUpdate,
    DropshipperPayoutRead,
    DropshipperProfileRead,
    DropshipperTopupCreateRequest,
    DropshipperTopupListResponse,
    DropshipperTopupRead,
    DropshipperWalletSummary,
    DropshipperWalletTransactionListResponse,
    DropshipperWalletTransactionRead,
    WalletOrderBreakdownRead,
    WalletReconciliationMismatch,
    WalletReconciliationReportRead,
)
from app.services import (
    audit_service,
    dropship_history_service,
    dropship_payout_schedule_service,
    dropshipping_service,
    notification_service,
)

ACTIVE_DROPSHIP_ORDER_STATUSES = ("new", "confirmed", "packed", "shipped")
IN_TRANSIT_RTO_ORDER_STATUSES = ("confirmed", "packed", "shipped")


def _is_sqlite(db: AsyncSession) -> bool:
    try:
        bind = db.get_bind()
        return bind is not None and bind.dialect.name == "sqlite"
    except Exception:
        return True


def _utc_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


async def _get_settings(db: AsyncSession) -> DropshippingSettings:
    """Read singleton settings without committing (safe inside outer transactions)."""
    from decimal import Decimal

    row = await db.get(DropshippingSettings, 1)
    if row is None:
        return DropshippingSettings(
            id=1,
            enabled=True,
            registration_fee=0,
            new_seller_max_active_orders=5,
            trusted_delivery_threshold=5,
            trusted_max_rto_percent=30,
            negative_wallet_limit=-300,
            payout_unlock_days=3,
            require_cod_reconciled=False,
            min_withdrawal_amount=500,
            rto_charge_mode=RtoChargeMode.ORDER_SHIPPING.value,
            rto_fixed_fee=130,
            platform_fee_percent=0,
            packaging_fee_flat=0,
            subscription_grace_days=7,
            auto_suspend_min_orders=15,
            mfs_payout_fee_type="percent",
            mfs_payout_fee_value=Decimal("0"),
            bank_payout_fee_flat=0,
        )
    return row


def compute_payout_fee(amount: int, method: str, settings: DropshippingSettings) -> tuple[int, int]:
    """Compute (payout_fee_amount, net_payout_amount) server-side for a payout method.

    Bank transfers use `bank_payout_fee_flat` (default 0 / Free).
    MFS transfers (bKash/Nagad/Rocket) use `mfs_payout_fee_type` ('percent' | 'flat')
    and `mfs_payout_fee_value`. Uses ROUND_HALF_UP so server and JS Math.round match.
    """
    from decimal import ROUND_HALF_UP, Decimal

    if method == PayoutMethod.BANK.value:
        fee = max(0, int(getattr(settings, "bank_payout_fee_flat", 0) or 0))
    else:
        fee_type = str(getattr(settings, "mfs_payout_fee_type", "percent") or "percent").lower()
        raw_val = getattr(settings, "mfs_payout_fee_value", 0) or 0
        dec_val = Decimal(str(raw_val))
        if dec_val <= 0:
            fee = 0
        elif fee_type == "flat":
            fee = max(0, int(dec_val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
        else:
            fee = max(
                0,
                int(
                    (Decimal(amount) * dec_val / Decimal(100)).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                ),
            )
    net = amount - fee
    return fee, net


async def _lock_profile_by_user(db: AsyncSession, user_id: uuid.UUID) -> DropshipperProfile | None:
    stmt = select(DropshipperProfile).where(DropshipperProfile.user_id == user_id)
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def _lock_profile_by_id(db: AsyncSession, profile_id: uuid.UUID) -> DropshipperProfile | None:
    stmt = select(DropshipperProfile).where(DropshipperProfile.id == profile_id)
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def _insert_ledger_tx(db: AsyncSession, tx: DropshipperWalletTransaction) -> bool:
    """Insert a wallet ledger row idempotently. Returns False if idempotency_key already exists."""
    existing = await db.scalar(
        select(DropshipperWalletTransaction.id).where(
            DropshipperWalletTransaction.idempotency_key == tx.idempotency_key
        )
    )
    if existing is not None:
        return False
    try:
        async with db.begin_nested():
            db.add(tx)
            await db.flush()
        return True
    except IntegrityError:
        return False


def _tx_to_read(
    tx: DropshipperWalletTransaction,
    *,
    order_number: str | None = None,
) -> DropshipperWalletTransactionRead:
    return DropshipperWalletTransactionRead(
        id=tx.id,
        order_id=tx.order_id,
        order_number=order_number,
        payout_id=tx.payout_id,
        topup_id=tx.topup_id,
        entry_type=WalletEntryType(tx.entry_type),
        amount=tx.amount,
        balance_bucket=WalletBucket(tx.balance_bucket),
        running_balance=tx.running_balance,
        unlock_at=tx.unlock_at,
        unlocked_at=tx.unlocked_at,
        note=tx.note,
        created_at=tx.created_at,
    )


def _payout_to_read(
    payout: DropshipperPayoutRequest,
    *,
    settings: DropshippingSettings | None = None,
    now: datetime | None = None,
) -> DropshipperPayoutRead:
    can_cancel = (
        dropship_payout_schedule_service.can_partner_cancel_payout(payout, settings, now=now)
        if settings is not None
        else (payout.status == PayoutRequestStatus.PENDING.value)
    )
    fee_amount = int(getattr(payout, "payout_fee_amount", 0) or 0)
    raw_net = getattr(payout, "net_payout_amount", None)
    net_amount = int(raw_net) if raw_net is not None else (payout.amount - fee_amount)
    return DropshipperPayoutRead(
        id=payout.id,
        dropshipper_id=payout.dropshipper_id,
        payout_method_id=payout.payout_method_id,
        amount=payout.amount,
        payout_fee_amount=fee_amount,
        net_payout_amount=net_amount,
        status=PayoutRequestStatus(payout.status),
        payout_method=PayoutMethod(payout.payout_method),
        payout_account_number=payout.payout_account_number,
        payout_account_name=payout.payout_account_name,
        bank_name=payout.bank_name,
        bank_branch=payout.bank_branch,
        routing_number=payout.routing_number,
        transaction_id=payout.transaction_id,
        admin_note=payout.admin_note,
        processed_at=payout.processed_at,
        scheduled_payout_date=payout.scheduled_payout_date,
        cancelled_at=payout.cancelled_at,
        cancel_reason=payout.cancel_reason,
        cancelled_by_partner=payout.cancelled_at is not None,
        can_cancel=can_cancel,
        created_at=payout.created_at,
        updated_at=payout.updated_at,
    )


async def _effective_min_withdrawal(
    db: AsyncSession,
    user_id: uuid.UUID,
    settings: DropshippingSettings,
) -> int:
    """Resolve effective minimum withdrawal amount (allows higher plans to have a lower minimum)."""
    from app.services import dropship_subscription_service

    global_min = int(settings.min_withdrawal_amount)
    try:
        eff = await dropship_subscription_service.resolve_effective_plan(db, user_id)
        plan_min = getattr(eff.plan, "min_withdrawal_amount", None)
        if plan_min is not None and int(plan_min) >= 0:
            return int(plan_min)
    except Exception:  # noqa: BLE001
        pass
    return global_min


def normalize_trx_id(raw: str) -> str:
    """Normalise a payment TrxID: strip, remove inner whitespace, upper-case."""
    return "".join(raw.strip().split()).upper()


async def ensure_unique_trx_id(
    db: AsyncSession,
    *,
    payment_method: str,
    transaction_id: str,
) -> str:
    """Enforce cross-table TrxID uniqueness across top-ups and manual plan payments.

    Rejected requests never block reuse. On PostgreSQL, takes a transaction-scoped
    advisory lock on (method, normalised TrxID) to prevent concurrent cross-table races.
    """
    from sqlalchemy import or_, text

    from app.models.dropshipper_subscription import DropshipperPlanPaymentRequest

    method = payment_method.strip().lower()
    norm = normalize_trx_id(transaction_id)
    if not norm:
        raise UnprocessableError("Transaction ID cannot be blank")

    if not _is_sqlite(db):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"trx:{method}:{norm}"},
        )

    dup_msg = "This TrxID has already been used."
    dup_msg_bn = "এই TrxID ইতিমধ্যে ব্যবহার করা হয়েছে।"

    existing_topup = await db.scalar(
        select(DropshipperTopupRequest.id).where(
            func.lower(DropshipperTopupRequest.payment_method) == method,
            DropshipperTopupRequest.status != TopupRequestStatus.REJECTED.value,
            or_(
                DropshipperTopupRequest.trx_id_normalized == norm,
                func.upper(func.replace(func.trim(DropshipperTopupRequest.transaction_id), " ", ""))
                == norm,
            ),
        )
    )
    if existing_topup is not None:
        raise ConflictError(dup_msg, code="duplicate_trx_id", message_bn=dup_msg_bn)

    existing_plan_pay = await db.scalar(
        select(DropshipperPlanPaymentRequest.id).where(
            func.lower(DropshipperPlanPaymentRequest.payment_method) == method,
            DropshipperPlanPaymentRequest.status != "rejected",
            or_(
                DropshipperPlanPaymentRequest.trx_id_normalized == norm,
                func.upper(
                    func.replace(func.trim(DropshipperPlanPaymentRequest.transaction_id), " ", "")
                )
                == norm,
            ),
        )
    )
    if existing_plan_pay is not None:
        raise ConflictError(dup_msg, code="duplicate_trx_id", message_bn=dup_msg_bn)

    return norm


async def find_duplicate_trx_keys(db: AsyncSession) -> set[tuple[str, str]]:
    """Return (lower(method), normalized_trx_id) pairs shared by >1 non-rejected request."""
    from collections import Counter

    from app.models.dropshipper_subscription import DropshipperPlanPaymentRequest

    counts: Counter[tuple[str, str]] = Counter()
    topup_rows = (
        await db.execute(
            select(
                DropshipperTopupRequest.payment_method,
                DropshipperTopupRequest.transaction_id,
            ).where(DropshipperTopupRequest.status != TopupRequestStatus.REJECTED.value)
        )
    ).all()
    for method, trx in topup_rows:
        norm = normalize_trx_id(trx or "")
        if norm:
            counts[(str(method).strip().lower(), norm)] += 1

    plan_rows = (
        await db.execute(
            select(
                DropshipperPlanPaymentRequest.payment_method,
                DropshipperPlanPaymentRequest.transaction_id,
            ).where(DropshipperPlanPaymentRequest.status != "rejected")
        )
    ).all()
    for method, trx in plan_rows:
        norm = normalize_trx_id(trx or "")
        if norm:
            counts[(str(method).strip().lower(), norm)] += 1

    return {k for k, v in counts.items() if v > 1}


def _topup_to_read(
    topup: DropshipperTopupRequest, *, has_duplicate_trx_id: bool = False
) -> DropshipperTopupRead:
    return DropshipperTopupRead(
        id=topup.id,
        dropshipper_id=topup.dropshipper_id,
        amount=topup.amount,
        payment_method=topup.payment_method,
        sender_number=topup.sender_number,
        transaction_id=topup.transaction_id,
        status=TopupRequestStatus(topup.status),
        admin_note=topup.admin_note,
        processed_at=topup.processed_at,
        created_at=topup.created_at,
        updated_at=topup.updated_at,
        has_duplicate_trx_id=has_duplicate_trx_id,
    )


async def count_active_dropship_orders(db: AsyncSession, dropshipper_id: uuid.UUID) -> int:
    count = await db.scalar(
        select(func.count(Order.id)).where(
            Order.dropshipper_id == dropshipper_id,
            Order.status.in_(ACTIVE_DROPSHIP_ORDER_STATUSES),
        )
    )
    return int(count or 0)


async def count_in_transit_dropship_orders(db: AsyncSession, dropshipper_id: uuid.UUID) -> int:
    """Count orders currently confirmed/packed/shipped that still carry RTO risk."""
    count = await db.scalar(
        select(func.count(Order.id)).where(
            Order.dropshipper_id == dropshipper_id,
            Order.status.in_(IN_TRANSIT_RTO_ORDER_STATUSES),
        )
    )
    return int(count or 0)


def compute_rto_reserve(
    profile: DropshipperProfile,
    settings: DropshippingSettings | None,
    in_transit_orders_count: int,
) -> tuple[int, int, int]:
    """Compute (configured_reserve, active_reserve_held, withdrawable_balance).

    Hybrid RTO Safety Reserve rule:
    - If ``in_transit_orders_count > 0``, hold ``configured_reserve`` (default 500 BDT,
      or ``profile.rto_reserve_override`` when set for Trusted Sellers).
    - If ``in_transit_orders_count == 0``, hold 0 so partner can withdraw 100% of available balance.
    """
    override = getattr(profile, "rto_reserve_override", None)
    if override is not None:
        configured = max(0, int(override))
    else:
        configured = max(0, int(getattr(settings, "dropship_rto_reserve_amount", 500) or 0))
    reserve_held = configured if in_transit_orders_count > 0 else 0
    withdrawable = max(0, int(profile.available_balance or 0) - reserve_held)
    return configured, reserve_held, withdrawable


# ---------------------------------------------------------------------------
# Automated Order Lifecycle Financial Hooks (Non-committing; caller commits)
# ---------------------------------------------------------------------------


async def on_dropship_order_delivered(db: AsyncSession, order: Order) -> bool:
    """Credit pending profit, increment delivered_count, and auto-promote tier.

    Idempotent via ``order:{order.id}:delivered_credit``. Does NOT commit.
    """
    if order.dropshipper_id is None:
        return False

    profile = await _lock_profile_by_user(db, order.dropshipper_id)
    if profile is None:
        return False

    settings = await _get_settings(db)
    raw_profit = int(order.dropship_profit_amount or 0)
    if raw_profit < 0:
        import structlog

        structlog.get_logger(__name__).warning(
            "dropship_negative_profit_clamped",
            order_id=str(order.id),
            order_number=order.number,
            raw_profit=raw_profit,
        )
        profit = 0
    else:
        profit = raw_profit
    delivered_at = _utc_aware(order.delivered_at) if order.delivered_at else datetime.now(UTC)
    unlock_at = delivered_at + timedelta(days=settings.payout_unlock_days)

    tx = DropshipperWalletTransaction(
        dropshipper_id=order.dropshipper_id,
        order_id=order.id,
        entry_type=WalletEntryType.CREDIT_PENDING.value,
        amount=profit,
        balance_bucket=WalletBucket.PENDING.value,
        unlock_at=unlock_at,
        unlocked_at=None,
        idempotency_key=f"order:{order.id}:delivered_credit",
        note=(
            f"Profit ৳{profit} credited (pending T+{settings.payout_unlock_days}d unlock) "
            f"for delivered order #{order.number}"
        ),
    )
    inserted = await _insert_ledger_tx(db, tx)
    if not inserted:
        return False

    profile.pending_balance += profit
    tx.running_balance = profile.pending_balance
    profile.delivered_count += 1
    if profit > 0:
        profile.total_earned += profit

    promoted = False
    total_final = profile.delivered_count + profile.returned_count
    rto_pct = (profile.returned_count / total_final) * 100.0 if total_final > 0 else 0.0
    max_rto_pct = int(getattr(settings, "trusted_max_rto_percent", 30) or 0)
    if (
        profile.tier == DropshipperTier.NEW.value
        and profile.delivered_count >= settings.trusted_delivery_threshold
        and rto_pct <= max_rto_pct
    ):
        profile.tier = DropshipperTier.TRUSTED.value
        promoted = True

    await db.flush()

    msg = (
        f"Order #{order.number} delivered! ৳{profit} profit added to your pending balance "
        f"(unlocks in {settings.payout_unlock_days} day(s))."
    )
    msg_bn = (
        f"অর্ডার #{order.number} ডেলিভারি হয়েছে! ৳{profit} প্রফিট আপনার পেন্ডিং ব্যালেন্সে যোগ হয়েছে "
        f"({settings.payout_unlock_days} দিন পর আনলক হবে)।"
    )
    if promoted:
        msg += " Congratulations — you have been promoted to Trusted Seller tier!"
        msg_bn += " অভিনন্দন — আপনি Trusted Seller হিসেবে উন্নীত হয়েছেন!"

    from app.services import dropship_notification_service

    await dropship_notification_service.notify_partner_event(
        db,
        profile=profile,
        user_id=order.dropshipper_id,
        category="money_payouts",
        title=f"Profit Credited: ৳{profit}",
        message=msg,
        title_bn=f"প্রফিট যোগ হয়েছে: ৳{profit}",
        message_bn=msg_bn,
        notif_type="dropshipper_delivered",
        order_id=order.id,
        order_number=order.number,
        url="/dropshipper/wallet",
        is_money_event=True,
        commit=False,
    )
    return True


async def on_dropship_order_returned(db: AsyncSession, order: Order) -> bool:
    """Debit RTO shipping charge from available_balance and reverse any pending profit.

    Idempotent via ``order:{order.id}:rto_debit`` & ``order:{order.id}:pending_reversal``.
    Does NOT commit.
    """
    if order.dropshipper_id is None:
        return False

    profile = await _lock_profile_by_user(db, order.dropshipper_id)
    if profile is None:
        return False

    settings = await _get_settings(db)
    rto_fee = (
        int(order.shipping or 0)
        if settings.rto_charge_mode == RtoChargeMode.ORDER_SHIPPING.value
        else int(settings.rto_fixed_fee)
    )
    now = datetime.now(UTC)

    rto_tx = DropshipperWalletTransaction(
        dropshipper_id=order.dropshipper_id,
        order_id=order.id,
        entry_type=WalletEntryType.DEBIT_RTO.value,
        amount=-rto_fee,
        balance_bucket=WalletBucket.AVAILABLE.value,
        idempotency_key=f"order:{order.id}:rto_debit",
        note=f"RTO shipping fee ৳{rto_fee} deducted for returned order #{order.number}",
    )
    rto_inserted = await _insert_ledger_tx(db, rto_tx)
    if rto_inserted:
        profile.available_balance -= rto_fee
        rto_tx.running_balance = profile.available_balance
        profile.returned_count += 1

    # Reverse any un-unlocked pending profit credit if the order was delivered then returned
    pending_tx = (
        await db.execute(
            select(DropshipperWalletTransaction).where(
                DropshipperWalletTransaction.order_id == order.id,
                DropshipperWalletTransaction.entry_type == WalletEntryType.CREDIT_PENDING.value,
                DropshipperWalletTransaction.unlocked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if pending_tx is not None:
        reversal_tx = DropshipperWalletTransaction(
            dropshipper_id=order.dropshipper_id,
            order_id=order.id,
            entry_type=WalletEntryType.DEBIT_RTO.value,
            amount=-pending_tx.amount,
            balance_bucket=WalletBucket.PENDING.value,
            idempotency_key=f"order:{order.id}:pending_reversal",
            note=f"Pending profit reversed for returned order #{order.number}",
        )
        if await _insert_ledger_tx(db, reversal_tx):
            pending_tx.unlocked_at = now
            profile.pending_balance -= pending_tx.amount
            reversal_tx.running_balance = profile.pending_balance
            if pending_tx.amount > 0:
                profile.total_earned = max(0, profile.total_earned - pending_tx.amount)
    else:
        from app.core.config import settings as app_settings

        if app_settings.dropship_profit_clawback_enabled:
            unlocked_tx = (
                await db.execute(
                    select(DropshipperWalletTransaction).where(
                        DropshipperWalletTransaction.order_id == order.id,
                        DropshipperWalletTransaction.entry_type
                        == WalletEntryType.UNLOCK_AVAILABLE.value,
                        DropshipperWalletTransaction.amount > 0,
                    )
                )
            ).scalar_one_or_none()
            if unlocked_tx is not None:
                clawback_tx = DropshipperWalletTransaction(
                    dropshipper_id=order.dropshipper_id,
                    order_id=order.id,
                    entry_type=WalletEntryType.PROFIT_CLAWBACK.value,
                    amount=-unlocked_tx.amount,
                    balance_bucket=WalletBucket.AVAILABLE.value,
                    idempotency_key=f"clawback:{order.id}",
                    note=(
                        f"Unlocked profit ৳{unlocked_tx.amount} clawed back for "
                        f"returned order #{order.number}"
                    ),
                )
                if await _insert_ledger_tx(db, clawback_tx):
                    profile.available_balance -= unlocked_tx.amount
                    clawback_tx.running_balance = profile.available_balance
                    profile.total_earned = max(0, profile.total_earned - unlocked_tx.amount)

    await db.flush()

    if rto_inserted:
        from app.services import dropship_notification_service

        await dropship_notification_service.notify_partner_event(
            db,
            profile=profile,
            user_id=order.dropshipper_id,
            category="money_payouts",
            title=f"RTO Fee Deducted: ৳{rto_fee}",
            message=(
                f"Order #{order.number} was returned. ৳{rto_fee} RTO fee has been deducted "
                f"from your available balance (current: ৳{profile.available_balance})."
            ),
            title_bn=f"রিটার্ন চার্জ কাটা হয়েছে: ৳{rto_fee}",
            message_bn=(
                f"অর্ডার #{order.number} রিটার্ন হয়েছে। আপনার ব্যালেন্স থেকে ৳{rto_fee} রিটার্ন চার্জ "
                f"কাটা হয়েছে (বর্তমান ব্যালেন্স: ৳{profile.available_balance})।"
            ),
            notif_type="dropshipper_rto",
            order_id=order.id,
            order_number=order.number,
            url="/dropshipper/wallet",
            is_money_event=True,
            commit=False,
        )
        await dropship_notification_service.maybe_notify_wallet_below_limit(
            db,
            profile=profile,
            max_negative_limit=abs(int(settings.negative_wallet_limit)),
        )
        await dropship_notification_service.maybe_alert_admin_partner_rto(
            db,
            profile=profile,
        )
    return rto_inserted


async def settle_matured_pending_profits(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> int:
    """Unlock matured pending profits into available_balance (automatically offsetting negative).

    Idempotent via ``unlock:{pending_tx.id}``. Does NOT commit.
    """
    profile = await _lock_profile_by_user(db, dropshipper_id)
    if profile is None:
        return 0

    settings = await _get_settings(db)
    current_time = _utc_aware(now) if now is not None else datetime.now(UTC)

    pending_rows = (
        await db.scalars(
            select(DropshipperWalletTransaction)
            .where(
                DropshipperWalletTransaction.dropshipper_id == dropshipper_id,
                DropshipperWalletTransaction.entry_type == WalletEntryType.CREDIT_PENDING.value,
                DropshipperWalletTransaction.unlocked_at.is_(None),
                DropshipperWalletTransaction.unlock_at.is_not(None),
            )
            .order_by(DropshipperWalletTransaction.created_at.asc())
        )
    ).all()

    unlocked_total = 0
    for tx in pending_rows:
        if tx.unlock_at is None or _utc_aware(tx.unlock_at) > current_time:
            continue

        if settings.require_cod_reconciled and tx.order_id is not None:
            shipment = (
                await db.execute(
                    select(CourierShipment).where(CourierShipment.order_id == tx.order_id)
                )
            ).scalar_one_or_none()
            if shipment is None or shipment.settled_at is None:
                continue

        unlock_tx = DropshipperWalletTransaction(
            dropshipper_id=dropshipper_id,
            order_id=tx.order_id,
            entry_type=WalletEntryType.UNLOCK_AVAILABLE.value,
            amount=tx.amount,
            balance_bucket=WalletBucket.AVAILABLE.value,
            idempotency_key=f"unlock:{tx.id}",
            note="Matured pending profit unlocked to available balance",
        )
        if await _insert_ledger_tx(db, unlock_tx):
            tx.unlocked_at = current_time
            profile.pending_balance -= tx.amount
            profile.available_balance += tx.amount
            unlock_tx.running_balance = profile.available_balance
            unlocked_total += tx.amount

    if unlocked_total != 0:
        await db.flush()
        from app.services import dropship_referral_service

        await dropship_referral_service.maybe_credit_delivery_milestone(db, dropshipper_id)
    return unlocked_total


# ---------------------------------------------------------------------------
# Dropshipper Wallet, Payouts & Top-Up Endpoints Logic
# ---------------------------------------------------------------------------


async def get_wallet_summary(
    db: AsyncSession, user: User, *, now: datetime | None = None
) -> DropshipperWalletSummary:
    unlocked = await settle_matured_pending_profits(db, user.id, now=now)
    if unlocked != 0:
        await db.commit()

    profile = await _lock_profile_by_user(db, user.id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    settings = await _get_settings(db)
    active_orders = await count_active_dropship_orders(db, user.id)
    in_transit_orders = await count_in_transit_dropship_orders(db, user.id)
    rto_reserve_configured, rto_reserve_amount, withdrawable_balance = compute_rto_reserve(
        profile, settings, in_transit_orders
    )
    total_completed = profile.delivered_count + profile.returned_count
    rto_rate = (
        round((profile.returned_count / total_completed) * 100, 2) if total_completed else 0.0
    )
    eff_min = await _effective_min_withdrawal(db, user.id, settings)
    sched = dropship_payout_schedule_service.compute_next_payout_schedule(settings, now=now)

    raw_fee_type = str(getattr(settings, "mfs_payout_fee_type", "percent") or "percent").lower()
    fee_type: Literal["percent", "flat"] = "flat" if raw_fee_type == "flat" else "percent"

    return DropshipperWalletSummary(
        pending_balance=profile.pending_balance,
        available_balance=profile.available_balance,
        locked_withdrawal_balance=profile.locked_withdrawal_balance,
        total_earned=profile.total_earned,
        total_withdrawn=profile.total_withdrawn,
        delivered_count=profile.delivered_count,
        returned_count=profile.returned_count,
        rto_rate=rto_rate,
        tier=DropshipperTier(profile.tier),
        status=DropshipperStatus(profile.status),
        active_orders_count=active_orders,
        new_seller_max_active_orders=settings.new_seller_max_active_orders,
        trusted_delivery_threshold=settings.trusted_delivery_threshold,
        trusted_max_rto_percent=int(getattr(settings, "trusted_max_rto_percent", 30) or 0),
        negative_wallet_limit=settings.negative_wallet_limit,
        min_withdrawal_amount=settings.min_withdrawal_amount,
        effective_min_withdrawal_amount=eff_min,
        payout_unlock_days=settings.payout_unlock_days,
        is_blocked_negative_wallet=profile.available_balance < settings.negative_wallet_limit,
        unlocked_just_now=unlocked,
        next_payout_date=sched.next_payout_date,
        next_payout_cutoff_at=sched.cutoff_at,
        payout_weekdays=sched.weekdays,
        payout_cutoff_hour_dhaka=sched.cutoff_hour_dhaka,
        in_transit_orders_count=in_transit_orders,
        rto_reserve_configured=rto_reserve_configured,
        rto_reserve_amount=rto_reserve_amount,
        withdrawable_balance=withdrawable_balance,
        mfs_payout_fee_type=fee_type,
        mfs_payout_fee_value=float(getattr(settings, "mfs_payout_fee_value", 0) or 0),
        bank_payout_fee_flat=int(getattr(settings, "bank_payout_fee_flat", 0) or 0),
    )


async def list_wallet_transactions(
    db: AsyncSession,
    user: User,
    *,
    entry_type: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> DropshipperWalletTransactionListResponse:
    unlocked = await settle_matured_pending_profits(db, user.id)
    if unlocked != 0:
        await db.commit()

    conds: list[Any] = [DropshipperWalletTransaction.dropshipper_id == user.id]
    if entry_type:
        conds.append(DropshipperWalletTransaction.entry_type == entry_type)

    total = int(
        await db.scalar(select(func.count(DropshipperWalletTransaction.id)).where(*conds)) or 0
    )
    rows = (
        await db.execute(
            select(DropshipperWalletTransaction, Order.number)
            .outerjoin(Order, Order.id == DropshipperWalletTransaction.order_id)
            .where(*conds)
            .order_by(DropshipperWalletTransaction.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    return DropshipperWalletTransactionListResponse(
        items=[_tx_to_read(tx, order_number=order_number) for tx, order_number in rows],
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
    )


async def create_payout_request(
    db: AsyncSession,
    user: User,
    payload: DropshipperPayoutCreateRequest,
    *,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> DropshipperPayoutRead:
    await settle_matured_pending_profits(db, user.id, now=now)

    settings = await _get_settings(db)
    if not settings.enabled:
        raise PermissionDeniedError("Dropshipping program is currently disabled")

    profile = await _lock_profile_by_user(db, user.id)
    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Only approved dropshippers can request payouts")

    effective_idem = (idempotency_key or payload.idempotency_key or "").strip() or None
    if effective_idem is not None:
        existing_payout = await db.scalar(
            select(DropshipperPayoutRequest).where(
                DropshipperPayoutRequest.dropshipper_id == user.id,
                DropshipperPayoutRequest.idempotency_key == effective_idem,
            )
        )
        if existing_payout is not None:
            return _payout_to_read(existing_payout, settings=settings, now=now)

    eff_min = await _effective_min_withdrawal(db, user.id, settings)
    if payload.amount < eff_min:
        raise UnprocessableError(
            f"Minimum withdrawal amount is ৳{eff_min}",
            code="payout_below_minimum",
            message_bn=f"সর্বনিম্ন উত্তোলনের পরিমাণ ৳{eff_min}।",
        )
    if profile.available_balance < payload.amount:
        raise UnprocessableError(
            f"Insufficient available balance (৳{profile.available_balance} available)",
            code="insufficient_available_balance",
            message_bn=f"পর্যাপ্ত উত্তোলনযোগ্য ব্যালেন্স নেই (বর্তমান ব্যালেন্স ৳{profile.available_balance})।",
        )

    in_transit_orders = await count_in_transit_dropship_orders(db, user.id)
    _, rto_reserve_amount, withdrawable_balance = compute_rto_reserve(
        profile, settings, in_transit_orders
    )
    if payload.amount > withdrawable_balance:
        raise UnprocessableError(
            f"৳{rto_reserve_amount} is held as RTO Safety Reserve while you have "
            f"{in_transit_orders} active/in-transit order(s). "
            f"Maximum withdrawable now is ৳{withdrawable_balance}.",
            code="rto_reserve_required",
            message_bn=(
                f"আপনার {in_transit_orders}টি অর্ডার চলমান থাকায় ৳{rto_reserve_amount} RTO সেফটি "
                f"রিজার্ভ হিসেবে সংরক্ষিত আছে। এখন সর্বোচ্চ ৳{withdrawable_balance} উত্তোলন করতে পারবেন।"
            ),
        )

    selected_saved_method: DropshipperPayoutMethod | None = None
    if payload.payout_method_id is not None:
        selected_saved_method = await db.scalar(
            select(DropshipperPayoutMethod).where(
                DropshipperPayoutMethod.id == payload.payout_method_id,
                DropshipperPayoutMethod.dropshipper_id == user.id,
            )
        )
        if selected_saved_method is None:
            raise NotFoundError("Saved payout method not found")
    else:
        # Verified payout account enforcement (never allow arbitrary unverified account override)
        if not (profile.payout_account_number or "").strip():
            # Fall back to default verified saved method if profile legacy field is blank
            selected_saved_method = await db.scalar(
                select(DropshipperPayoutMethod)
                .where(
                    DropshipperPayoutMethod.dropshipper_id == user.id,
                    DropshipperPayoutMethod.is_verified.is_(True),
                )
                .order_by(
                    DropshipperPayoutMethod.is_default.desc(),
                    DropshipperPayoutMethod.created_at.desc(),
                )
                .limit(1)
            )
            if selected_saved_method is None:
                raise UnprocessableError(
                    "Verified payout account number is required before requesting a payout",
                    code="payout_account_not_verified",
                    message_bn="পেআউট অনুরোধ করার আগে একটি যাচাইকৃত পেআউট অ্যাকাউন্ট নম্বর প্রয়োজন।",
                )
        elif (
            payload.payout_method is not None
            and payload.payout_method.value != profile.payout_method
        ) or (
            payload.payout_account_number is not None
            and payload.payout_account_number.strip() != profile.payout_account_number.strip()
        ):
            raise UnprocessableError(
                "Payouts can only be sent to your verified payout account. "
                "Submit a payout account change request to update it.",
                code="payout_account_not_verified",
                message_bn=(
                    "পেআউট শুধু আপনার যাচাইকৃত অ্যাকাউন্টে পাঠানো যাবে। "
                    "অ্যাকাউন্ট পরিবর্তন করতে পরিবর্তন অনুরোধ জমা দিন।"
                ),
            )

    # Respect payout-account change request pending/cooldown rule
    if profile.payout_account_change_pending:
        raise UnprocessableError(
            "Payouts are paused while your payout account change request is pending admin review.",
            code="payout_account_pending_verification",
            message_bn="আপনার পেআউট অ্যাকাউন্ট পরিবর্তনের অনুরোধ অ্যাডমিন যাচাই না করা পর্যন্ত পেআউট স্থগিত আছে।",
        )
    current_utc = _utc_aware(now) if now is not None else datetime.now(UTC)
    pending_change = await db.scalar(
        select(DropshipperPayoutAccountChangeRequest.id).where(
            DropshipperPayoutAccountChangeRequest.dropshipper_id == user.id,
            DropshipperPayoutAccountChangeRequest.status == "pending",
        )
    )
    if pending_change is not None:
        raise UnprocessableError(
            "You have a pending payout account change request. "
            "Wait for admin review before requesting a withdrawal.",
            code="payout_account_change_pending",
        )
    cooldown_hours = _resolve_cooldown_hours(settings)
    if cooldown_hours > 0:
        recent_approved = await db.scalar(
            select(DropshipperPayoutAccountChangeRequest.processed_at)
            .where(
                DropshipperPayoutAccountChangeRequest.dropshipper_id == user.id,
                DropshipperPayoutAccountChangeRequest.status == "approved",
                DropshipperPayoutAccountChangeRequest.processed_at.is_not(None),
            )
            .order_by(DropshipperPayoutAccountChangeRequest.processed_at.desc())
            .limit(1)
        )
        if recent_approved is not None:
            elapsed = current_utc - _utc_aware(recent_approved)
            if elapsed < timedelta(hours=cooldown_hours):
                raise UnprocessableError(
                    f"Payouts are paused for {cooldown_hours} hours after a payout account change "
                    "for security.",
                    code="payout_account_change_cooldown",
                )

    method_for_cooldown = selected_saved_method
    if method_for_cooldown is None and cooldown_hours > 0:
        method_for_cooldown = await db.scalar(
            select(DropshipperPayoutMethod)
            .where(
                DropshipperPayoutMethod.dropshipper_id == user.id,
                DropshipperPayoutMethod.method == profile.payout_method,
                DropshipperPayoutMethod.account_number
                == (profile.payout_account_number or "").strip(),
            )
            .order_by(
                DropshipperPayoutMethod.is_default.desc(), DropshipperPayoutMethod.created_at.desc()
            )
            .limit(1)
        )
    if method_for_cooldown is not None and cooldown_hours > 0:
        in_cooldown, _ends_at, rem_seconds = _compute_payout_method_cooldown(
            method_for_cooldown, cooldown_hours, now=current_utc
        )
        if in_cooldown:
            rem_en, rem_bn = _format_cooldown_remaining(rem_seconds)
            raise UnprocessableError(
                f"This payout method is in a {cooldown_hours}-hour security cooldown "
                f"({rem_en} remaining). Please wait or choose an older verified payout method.",
                code="payout_method_cooldown",
                message_bn=(
                    f"নিরাপত্তার জন্য এই পেআউট মেথডে {cooldown_hours} ঘণ্টার কুলডাউন চলছে "
                    f"({rem_bn} বাকি)। অনুগ্রহ করে অপেক্ষা করুন অথবা পুরোনো যাচাইকৃত মেথড নির্বাচন করুন।"
                ),
            )

    if selected_saved_method is not None:
        method = selected_saved_method.method
        account_number = selected_saved_method.account_number.strip()
        account_name = selected_saved_method.account_name
        bank_name = selected_saved_method.bank_name
        bank_branch = selected_saved_method.branch_name
        routing_number = selected_saved_method.routing_number
        method_id: uuid.UUID | None = selected_saved_method.id
    else:
        method = profile.payout_method
        account_number = profile.payout_account_number.strip()
        account_name = profile.payout_account_name
        bank_name = profile.bank_name
        bank_branch = profile.bank_branch
        routing_number = None
        method_id = None
    masked_acc = dropship_payout_schedule_service.mask_payout_account(account_number)
    sched = dropship_payout_schedule_service.compute_next_payout_schedule(settings, now=current_utc)
    payout_fee_amount, net_payout_amount = compute_payout_fee(payload.amount, method, settings)
    if net_payout_amount <= 0:
        raise UnprocessableError(
            "Requested amount must be greater than the applicable payout fee.",
            code="payout_fee_exceeds_amount",
            message_bn="উত্তোলনের পরিমাণ অবশ্যই প্রযোজ্য পেআউট ফি-এর চেয়ে বেশি হতে হবে।",
        )

    payout = DropshipperPayoutRequest(
        dropshipper_id=user.id,
        payout_method_id=method_id,
        amount=payload.amount,
        payout_fee_amount=payout_fee_amount,
        net_payout_amount=net_payout_amount,
        status=PayoutRequestStatus.PENDING.value,
        payout_method=method,
        payout_account_number=account_number,
        payout_account_name=account_name,
        bank_name=bank_name,
        bank_branch=bank_branch,
        routing_number=routing_number,
        scheduled_payout_date=sched.next_payout_date,
        idempotency_key=effective_idem,
    )
    db.add(payout)
    await db.flush()

    profile.available_balance -= payload.amount
    profile.locked_withdrawal_balance += payload.amount

    lock_tx = DropshipperWalletTransaction(
        dropshipper_id=user.id,
        payout_id=payout.id,
        entry_type=WalletEntryType.DEBIT_WITHDRAWAL_LOCK.value,
        amount=-payload.amount,
        balance_bucket=WalletBucket.LOCKED.value,
        running_balance=profile.available_balance,
        idempotency_key=f"payout:{payout.id}:lock",
        note=(
            f"Withdrawal request locked (৳{payload.amount} via {method}, "
            f"scheduled {sched.next_payout_date})"
        ),
    )
    await _insert_ledger_tx(db, lock_tx)

    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.PAYOUT_REQUESTED,
        actor_type=AccountEventActorType.PARTNER,
        actor_user_id=user.id,
        amount=payload.amount,
        method=method,
        status=PayoutRequestStatus.PENDING.value,
        metadata={
            "payout_id": str(payout.id),
            "scheduled_payout_date": sched.next_payout_date,
            "account_masked": masked_acc,
        },
    )
    await db.commit()
    await db.refresh(payout)

    from app.services import dropship_notification_service

    await dropship_notification_service.notify_admin_dropship_event(
        db,
        event_type="payout_requested",
        title=f"Payout Request: ৳{payout.amount} ({profile.shop_name})",
        body=(
            f"{profile.shop_name} requested ৳{payout.amount} via "
            f"{payout.payout_method.upper()} ({masked_acc}) for {sched.next_payout_date}."
        ),
        telegram_lines=[
            f"Shop: {profile.shop_name}",
            f"Amount: ৳{payout.amount}",
            f"Method: {payout.payout_method.upper()} ({masked_acc})",
            f"Scheduled Run: {sched.next_payout_date}",
        ],
        admin_path="/admin/dropshipping/payouts",
        entity_id=str(payout.id),
    )
    await dropship_notification_service.notify_partner_event(
        db,
        profile=profile,
        user_id=user.id,
        category="money_payouts",
        title=f"Payout Queued for {sched.next_payout_date}: ৳{payout.amount}",
        message=(
            f"Your withdrawal request of ৳{payout.amount} to "
            f"{payout.payout_method.upper()} ({masked_acc}) is queued for {sched.next_payout_date}."
        ),
        title_bn=f"পেআউট অনুরোধ জমা ({sched.next_payout_date}): ৳{payout.amount}",
        message_bn=(
            f"আপনার ৳{payout.amount} উত্তোলনের অনুরোধ "
            f"({payout.payout_method.upper()} - {masked_acc}) "
            f"{sched.next_payout_date} তারিখের পেআউট রানে যুক্ত হয়েছে।"
        ),
        notif_type="dropshipper_payout",
        url="/dropshipper/wallet",
        is_money_event=True,
        commit=True,
    )
    return _payout_to_read(payout, settings=settings, now=current_utc)


async def list_my_payouts(
    db: AsyncSession,
    user: User,
    *,
    page: int = 1,
    page_size: int = 20,
) -> DropshipperPayoutListResponse:
    unlocked = await settle_matured_pending_profits(db, user.id)
    if unlocked != 0:
        await db.commit()

    settings = await _get_settings(db)
    cond = DropshipperPayoutRequest.dropshipper_id == user.id
    total = int(await db.scalar(select(func.count(DropshipperPayoutRequest.id)).where(cond)) or 0)
    rows = (
        await db.scalars(
            select(DropshipperPayoutRequest)
            .where(cond)
            .order_by(DropshipperPayoutRequest.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return DropshipperPayoutListResponse(
        items=[_payout_to_read(p, settings=settings) for p in rows],
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
    )


async def create_topup_request(
    db: AsyncSession,
    user: User,
    payload: DropshipperTopupCreateRequest,
    *,
    idempotency_key: str | None = None,
) -> DropshipperTopupRead:
    user_id = user.id
    profile = await _lock_profile_by_user(db, user_id)
    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Only approved dropshippers can submit wallet top-ups")

    client_key = (idempotency_key or "").strip()[:160] or None
    if client_key is not None:
        existing = await db.scalar(
            select(DropshipperTopupRequest).where(
                DropshipperTopupRequest.dropshipper_id == user_id,
                DropshipperTopupRequest.idempotency_key == client_key,
            )
        )
        if existing is not None:
            return _topup_to_read(existing)

    from app.core.config import settings as app_settings

    pending_topups = int(
        await db.scalar(
            select(func.count(DropshipperTopupRequest.id)).where(
                DropshipperTopupRequest.dropshipper_id == user_id,
                DropshipperTopupRequest.status == TopupRequestStatus.PENDING.value,
            )
        )
        or 0
    )
    if pending_topups >= app_settings.dropship_max_pending_topups:
        raise ConflictError(
            f"You already have {pending_topups} pending top-up requests. "
            "Please wait for admin review before submitting another.",
            code="max_pending_topups",
        )

    norm_trx = await ensure_unique_trx_id(
        db,
        payment_method=payload.payment_method,
        transaction_id=payload.transaction_id,
    )

    topup = DropshipperTopupRequest(
        dropshipper_id=user_id,
        amount=payload.amount,
        payment_method=payload.payment_method,
        sender_number=payload.sender_number,
        transaction_id=payload.transaction_id,
        trx_id_normalized=norm_trx,
        idempotency_key=client_key,
        status=TopupRequestStatus.PENDING.value,
    )
    try:
        async with db.begin_nested():
            db.add(topup)
            await db.flush()
    except IntegrityError as exc:
        if client_key is not None:
            replayed = await db.scalar(
                select(DropshipperTopupRequest).where(
                    DropshipperTopupRequest.dropshipper_id == user_id,
                    DropshipperTopupRequest.idempotency_key == client_key,
                )
            )
            if replayed is not None:
                return _topup_to_read(replayed)
        raise ConflictError(
            "এই TrxID ইতিমধ্যে ব্যবহার করা হয়েছে। / This TrxID has already been used.",
            code="duplicate_trx_id",
        ) from exc

    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user_id,
        event_type=AccountEventType.TOPUP_SUBMITTED,
        actor_type=AccountEventActorType.PARTNER,
        actor_user_id=user_id,
        amount=payload.amount,
        method=payload.payment_method,
        reference=payload.transaction_id,
        status=TopupRequestStatus.PENDING.value,
        metadata={"topup_id": str(topup.id)},
    )
    await db.commit()
    await db.refresh(topup)

    from app.services import dropship_notification_service

    await dropship_notification_service.notify_admin_dropship_event(
        db,
        event_type="topup_requested",
        title=f"Wallet Top-Up Request: ৳{topup.amount} ({profile.shop_name})",
        body=(
            f"{profile.shop_name} submitted a ৳{topup.amount} top-up via "
            f"{topup.payment_method} (TrxID: {topup.transaction_id})."
        ),
        telegram_lines=[
            f"Shop: {profile.shop_name} ({profile.shop_phone})",
            f"Amount: ৳{topup.amount} via {topup.payment_method}",
            f"Sender: {topup.sender_number} · TrxID: {topup.transaction_id}",
        ],
        admin_path="/admin/dropshipping/topups",
        entity_id=str(topup.id),
    )
    return _topup_to_read(topup)


async def list_my_topups(
    db: AsyncSession,
    user: User,
    *,
    page: int = 1,
    page_size: int = 20,
) -> DropshipperTopupListResponse:
    cond = DropshipperTopupRequest.dropshipper_id == user.id
    total = int(await db.scalar(select(func.count(DropshipperTopupRequest.id)).where(cond)) or 0)
    rows = (
        await db.scalars(
            select(DropshipperTopupRequest)
            .where(cond)
            .order_by(DropshipperTopupRequest.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return DropshipperTopupListResponse(
        items=[_topup_to_read(t) for t in rows],
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
    )


# ---------------------------------------------------------------------------
# Saved Payout Methods (bKash / Nagad / Rocket / Bank)
# ---------------------------------------------------------------------------


def _resolve_cooldown_hours(settings: DropshippingSettings) -> int:
    raw = getattr(settings, "payout_account_change_cooldown_hours", None)
    if raw is None:
        return 48
    return max(0, int(raw))


def _compute_payout_method_cooldown(
    row: DropshipperPayoutMethod,
    cooldown_hours: int,
    *,
    now: datetime | None = None,
) -> tuple[bool, datetime | None, int]:
    """Return `(in_cooldown, cooldown_ends_at, remaining_seconds)` for a payout method."""
    if cooldown_hours <= 0 or row.created_at is None:
        return False, None, 0
    current = _utc_aware(now) if now is not None else datetime.now(UTC)
    ends_at = _utc_aware(row.created_at) + timedelta(hours=cooldown_hours)
    if current < ends_at:
        rem = max(1, int(math.ceil((ends_at - current).total_seconds())))
        return True, ends_at, rem
    return False, None, 0


def _format_cooldown_remaining(remaining_seconds: int) -> tuple[str, str]:
    """Format remaining cooldown seconds into compact EN & BN strings (e.g. '47h 30m')."""
    total_mins = max(1, int(math.ceil(remaining_seconds / 60)))
    hours, mins = divmod(total_mins, 60)
    if hours > 0 and mins > 0:
        return f"{hours}h {mins}m", f"{hours} ঘণ্টা {mins} মিনিট"
    if hours > 0:
        return f"{hours}h", f"{hours} ঘণ্টা"
    return f"{mins}m", f"{mins} মিনিট"


def _payout_method_to_read(
    row: DropshipperPayoutMethod,
    *,
    cooldown_hours: int = 48,
    now: datetime | None = None,
) -> DropshipperPayoutMethodRead:
    in_cooldown, ends_at, rem_seconds = _compute_payout_method_cooldown(
        row, cooldown_hours, now=now
    )
    # A method is ready/verified once its security cooldown has elapsed (or cooldown is 0).
    effective_verified = not in_cooldown
    return DropshipperPayoutMethodRead(
        id=row.id,
        dropshipper_id=row.dropshipper_id,
        method=PayoutMethod(row.method),
        account_name=row.account_name,
        account_number=row.account_number,
        bank_name=row.bank_name,
        branch_name=row.branch_name,
        routing_number=row.routing_number,
        is_default=bool(row.is_default),
        is_verified=effective_verified,
        in_cooldown=in_cooldown,
        cooldown_ends_at=ends_at,
        cooldown_remaining_seconds=rem_seconds,
        cooldown_hours=max(0, cooldown_hours),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _sync_default_method_to_profile(
    profile: DropshipperProfile, method_row: DropshipperPayoutMethod
) -> None:
    """Keep legacy profile payout columns in sync with the active default saved method."""
    profile.payout_method = method_row.method
    profile.payout_account_number = method_row.account_number
    profile.payout_account_name = method_row.account_name
    profile.bank_name = method_row.bank_name
    profile.bank_branch = method_row.branch_name


async def list_my_payout_methods(
    db: AsyncSession, user: User
) -> DropshipperPayoutMethodListResponse:
    settings = await _get_settings(db)
    cooldown_hours = _resolve_cooldown_hours(settings)
    now = datetime.now(UTC)
    rows = list(
        (
            await db.scalars(
                select(DropshipperPayoutMethod)
                .where(DropshipperPayoutMethod.dropshipper_id == user.id)
                .order_by(
                    DropshipperPayoutMethod.is_default.desc(),
                    DropshipperPayoutMethod.created_at.desc(),
                )
            )
        ).all()
    )
    # Backward compatibility: auto-seed existing profile payout account once if table has 0 rows
    if not rows:
        profile = await db.scalar(
            select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
        )
        if profile is not None and (profile.payout_account_number or "").strip():
            seeded_at = profile.approved_at or profile.created_at or now
            seeded = DropshipperPayoutMethod(
                dropshipper_id=user.id,
                method=profile.payout_method or PayoutMethod.BKASH.value,
                account_name=profile.payout_account_name or "",
                account_number=profile.payout_account_number.strip(),
                bank_name=profile.bank_name,
                branch_name=profile.bank_branch,
                routing_number=None,
                is_default=True,
                is_verified=True,
                created_at=seeded_at,
                updated_at=seeded_at,
            )
            db.add(seeded)
            await db.commit()
            await db.refresh(seeded)
            rows = [seeded]
    return DropshipperPayoutMethodListResponse(
        items=[_payout_method_to_read(r, cooldown_hours=cooldown_hours, now=now) for r in rows],
        total=len(rows),
    )


async def create_my_payout_method(
    db: AsyncSession,
    user: User,
    payload: DropshipperPayoutMethodCreate,
) -> DropshipperPayoutMethodRead:
    profile = await _lock_profile_by_user(db, user.id)
    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Only approved dropshippers can manage payout methods")

    settings = await _get_settings(db)
    cooldown_hours = _resolve_cooldown_hours(settings)
    now = datetime.now(UTC)

    existing = list(
        (
            await db.scalars(
                select(DropshipperPayoutMethod).where(
                    DropshipperPayoutMethod.dropshipper_id == user.id
                )
            )
        ).all()
    )
    make_default = bool(payload.is_default) or len(existing) == 0
    if make_default:
        for row in existing:
            row.is_default = False

    created = DropshipperPayoutMethod(
        dropshipper_id=user.id,
        method=payload.method.value,
        account_name=payload.account_name,
        account_number=payload.account_number.strip(),
        bank_name=payload.bank_name if payload.method == PayoutMethod.BANK else None,
        branch_name=payload.branch_name if payload.method == PayoutMethod.BANK else None,
        routing_number=payload.routing_number if payload.method == PayoutMethod.BANK else None,
        is_default=make_default,
        is_verified=(cooldown_hours == 0),
        created_at=now,
        updated_at=now,
    )
    db.add(created)
    if make_default:
        _sync_default_method_to_profile(profile, created)
    await db.commit()
    await db.refresh(created)
    return _payout_method_to_read(created, cooldown_hours=cooldown_hours, now=now)


async def update_my_payout_method(
    db: AsyncSession,
    user: User,
    method_id: uuid.UUID,
    payload: DropshipperPayoutMethodUpdate,
) -> DropshipperPayoutMethodRead:
    profile = await _lock_profile_by_user(db, user.id)
    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Only approved dropshippers can manage payout methods")

    settings = await _get_settings(db)
    cooldown_hours = _resolve_cooldown_hours(settings)
    now = datetime.now(UTC)

    target = await db.scalar(
        select(DropshipperPayoutMethod).where(
            DropshipperPayoutMethod.id == method_id,
            DropshipperPayoutMethod.dropshipper_id == user.id,
        )
    )
    if target is None:
        raise NotFoundError("Payout method not found")

    prev_destination = (
        target.method,
        (target.account_number or "").strip(),
        target.bank_name,
        target.branch_name,
        target.routing_number,
    )

    next_method = payload.method.value if payload.method is not None else target.method
    next_bank = payload.bank_name if payload.bank_name is not None else target.bank_name
    if next_method == PayoutMethod.BANK.value and not (next_bank or "").strip():
        raise UnprocessableError("Bank name is required for bank payout methods")

    target.method = next_method
    if payload.account_name is not None:
        target.account_name = payload.account_name
    if payload.account_number is not None:
        target.account_number = payload.account_number.strip()
    if next_method == PayoutMethod.BANK.value:
        if payload.bank_name is not None:
            target.bank_name = payload.bank_name
        if payload.branch_name is not None:
            target.branch_name = payload.branch_name
        if payload.routing_number is not None:
            target.routing_number = payload.routing_number
    else:
        target.bank_name = None
        target.branch_name = None
        target.routing_number = None

    next_destination = (
        target.method,
        (target.account_number or "").strip(),
        target.bank_name,
        target.branch_name,
        target.routing_number,
    )
    if next_destination != prev_destination:
        target.created_at = now
        target.is_verified = cooldown_hours == 0

    if payload.is_default is True:
        others = list(
            (
                await db.scalars(
                    select(DropshipperPayoutMethod).where(
                        DropshipperPayoutMethod.dropshipper_id == user.id,
                        DropshipperPayoutMethod.id != target.id,
                    )
                )
            ).all()
        )
        for row in others:
            row.is_default = False
        target.is_default = True

    if target.is_default:
        _sync_default_method_to_profile(profile, target)

    await db.commit()
    await db.refresh(target)
    return _payout_method_to_read(target, cooldown_hours=cooldown_hours, now=now)


async def set_default_payout_method(
    db: AsyncSession,
    user: User,
    method_id: uuid.UUID,
) -> DropshipperPayoutMethodRead:
    return await update_my_payout_method(
        db, user, method_id, DropshipperPayoutMethodUpdate(is_default=True)
    )


async def delete_my_payout_method(
    db: AsyncSession,
    user: User,
    method_id: uuid.UUID,
) -> None:
    profile = await _lock_profile_by_user(db, user.id)
    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Only approved dropshippers can manage payout methods")

    target = await db.scalar(
        select(DropshipperPayoutMethod).where(
            DropshipperPayoutMethod.id == method_id,
            DropshipperPayoutMethod.dropshipper_id == user.id,
        )
    )
    if target is None:
        raise NotFoundError("Payout method not found")

    was_default = bool(target.is_default)
    await db.delete(target)
    await db.flush()

    if was_default:
        replacement = await db.scalar(
            select(DropshipperPayoutMethod)
            .where(DropshipperPayoutMethod.dropshipper_id == user.id)
            .order_by(DropshipperPayoutMethod.created_at.desc())
            .limit(1)
        )
        if replacement is not None:
            replacement.is_default = True
            _sync_default_method_to_profile(profile, replacement)

    await db.commit()


# ---------------------------------------------------------------------------
# Admin Payout, Top-Up & Superadmin Wallet Adjustment
# ---------------------------------------------------------------------------


async def admin_list_payouts(
    db: AsyncSession,
    *,
    status: str | None = None,
    scheduled_date: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> AdminDropshipperPayoutListResponse:
    settings = await _get_settings(db)
    conds: list[Any] = []
    if status:
        conds.append(DropshipperPayoutRequest.status == status)
    if scheduled_date:
        conds.append(DropshipperPayoutRequest.scheduled_payout_date == scheduled_date.strip())

    total = int(await db.scalar(select(func.count(DropshipperPayoutRequest.id)).where(*conds)) or 0)
    rows = (
        await db.execute(
            select(DropshipperPayoutRequest, DropshipperProfile, User)
            .join(
                DropshipperProfile,
                DropshipperProfile.user_id == DropshipperPayoutRequest.dropshipper_id,
            )
            .join(User, User.id == DropshipperPayoutRequest.dropshipper_id)
            .where(*conds)
            .order_by(DropshipperPayoutRequest.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    items = [
        AdminDropshipperPayoutRead(
            **_payout_to_read(payout, settings=settings).model_dump(),
            profile_id=profile.id,
            shop_name=profile.shop_name,
            shop_phone=profile.shop_phone,
            user_full_name=user.full_name,
        )
        for payout, profile, user in rows
    ]
    return AdminDropshipperPayoutListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
    )


async def admin_mark_payout_paid(
    db: AsyncSession,
    payout_id: uuid.UUID,
    payload: AdminPayoutMarkPaidRequest,
    actor: User,
) -> DropshipperPayoutRead:
    stmt = select(DropshipperPayoutRequest).where(DropshipperPayoutRequest.id == payout_id)
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    payout = (await db.execute(stmt)).scalar_one_or_none()
    if payout is None:
        raise NotFoundError("Payout request not found")
    if payout.status != PayoutRequestStatus.PENDING.value:
        raise ConflictError(f"Payout request is already {payout.status}")

    profile = await _lock_profile_by_user(db, payout.dropshipper_id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    paid_tx = DropshipperWalletTransaction(
        dropshipper_id=payout.dropshipper_id,
        payout_id=payout.id,
        entry_type=WalletEntryType.WITHDRAWAL_PAID.value,
        amount=-payout.amount,
        balance_bucket=WalletBucket.LOCKED.value,
        idempotency_key=f"payout:{payout.id}:paid",
        note=f"Payout paid via {payout.payout_method} (TrxID: {payload.transaction_id})",
        created_by=actor.id,
    )
    inserted = await _insert_ledger_tx(db, paid_tx)
    if not inserted:
        raise ConflictError("Payout was already processed")

    profile.locked_withdrawal_balance = max(0, profile.locked_withdrawal_balance - payout.amount)
    profile.total_withdrawn += payout.amount
    paid_tx.running_balance = profile.locked_withdrawal_balance

    payout.status = PayoutRequestStatus.PAID.value
    payout.transaction_id = payload.transaction_id.strip()
    payout.admin_note = payload.admin_note.strip()
    payout.processed_by = actor.id
    payout.processed_at = datetime.now(UTC)

    masked_acc = dropship_payout_schedule_service.mask_payout_account(payout.payout_account_number)
    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_PAYOUT_PAID,
        target_type="dropshipper_payout",
        target_id=payout.id,
        metadata={
            "dropshipper_id": str(payout.dropshipper_id),
            "amount": payout.amount,
            "transaction_id": payout.transaction_id,
            "account_masked": masked_acc,
        },
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=payout.dropshipper_id,
        event_type=AccountEventType.PAYOUT_PAID,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        amount=payout.amount,
        method=payout.payout_method,
        reference=payout.transaction_id,
        status=PayoutRequestStatus.PAID.value,
        reason=payout.admin_note or None,
        metadata={"payout_id": str(payout.id), "account_masked": masked_acc},
    )
    await db.commit()
    await db.refresh(payout)

    from app.services import dropship_notification_service

    await dropship_notification_service.notify_partner_event(
        db,
        profile=profile,
        user_id=payout.dropshipper_id,
        category="money_payouts",
        title=f"Payout Paid: ৳{payout.amount}",
        message=(
            f"Your withdrawal of ৳{payout.amount} has been sent to "
            f"{masked_acc} (TrxID: {payout.transaction_id})."
        ),
        title_bn=f"পেআউট পাঠানো হয়েছে: ৳{payout.amount}",
        message_bn=(
            f"আপনার ৳{payout.amount} উত্তোলনের টাকা {masked_acc} নম্বরে "
            f"পাঠানো হয়েছে (TrxID: {payout.transaction_id})।"
        ),
        notif_type="dropshipper_payout",
        url="/dropshipper/wallet",
        is_money_event=True,
        commit=True,
    )
    await dropship_notification_service.publish_admin_dropshipping_badges(db)
    return _payout_to_read(payout)


async def admin_reject_payout(
    db: AsyncSession,
    payout_id: uuid.UUID,
    payload: AdminPayoutRejectRequest,
    actor: User,
) -> DropshipperPayoutRead:
    stmt = select(DropshipperPayoutRequest).where(DropshipperPayoutRequest.id == payout_id)
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    payout = (await db.execute(stmt)).scalar_one_or_none()
    if payout is None:
        raise NotFoundError("Payout request not found")
    if payout.status != PayoutRequestStatus.PENDING.value:
        raise ConflictError(f"Payout request is already {payout.status}")

    profile = await _lock_profile_by_user(db, payout.dropshipper_id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    refund_tx = DropshipperWalletTransaction(
        dropshipper_id=payout.dropshipper_id,
        payout_id=payout.id,
        entry_type=WalletEntryType.WITHDRAWAL_REFUND.value,
        amount=payout.amount,
        balance_bucket=WalletBucket.AVAILABLE.value,
        idempotency_key=f"payout:{payout.id}:refund",
        note=f"Withdrawal rejected & refunded: {payload.reason.strip()}",
        created_by=actor.id,
    )
    inserted = await _insert_ledger_tx(db, refund_tx)
    if not inserted:
        raise ConflictError("Payout was already processed")

    profile.locked_withdrawal_balance = max(0, profile.locked_withdrawal_balance - payout.amount)
    profile.available_balance += payout.amount
    refund_tx.running_balance = profile.available_balance

    payout.status = PayoutRequestStatus.REJECTED.value
    payout.admin_note = payload.reason.strip()
    payout.processed_by = actor.id
    payout.processed_at = datetime.now(UTC)

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_PAYOUT_REJECTED,
        target_type="dropshipper_payout",
        target_id=payout.id,
        metadata={
            "dropshipper_id": str(payout.dropshipper_id),
            "amount": payout.amount,
            "reason": payout.admin_note,
        },
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=payout.dropshipper_id,
        event_type=AccountEventType.PAYOUT_REJECTED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        amount=payout.amount,
        method=payout.payout_method,
        status=PayoutRequestStatus.REJECTED.value,
        reason=payout.admin_note or None,
        metadata={"payout_id": str(payout.id)},
    )
    await db.commit()
    await db.refresh(payout)

    from app.services import dropship_notification_service

    await dropship_notification_service.notify_partner_event(
        db,
        profile=profile,
        user_id=payout.dropshipper_id,
        category="money_payouts",
        title=f"Payout Rejected: ৳{payout.amount}",
        message=(
            f"Your withdrawal of ৳{payout.amount} was rejected ({payout.admin_note}) "
            f"and refunded to your available balance."
        ),
        title_bn=f"পেআউট বাতিল হয়েছে: ৳{payout.amount}",
        message_bn=(
            f"আপনার ৳{payout.amount} উত্তোলনের অনুরোধ বাতিল হয়েছে ({payout.admin_note}) "
            "এবং টাকা ব্যালেন্সে ফেরত দেওয়া হয়েছে।"
        ),
        notif_type="dropshipper_payout",
        url="/dropshipper/wallet",
        is_money_event=True,
        commit=True,
    )
    await dropship_notification_service.publish_admin_dropshipping_badges(db)
    return _payout_to_read(payout)


async def admin_list_topups(
    db: AsyncSession,
    *,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> AdminDropshipperTopupListResponse:
    conds: list[Any] = []
    if status:
        conds.append(DropshipperTopupRequest.status == status)

    total = int(await db.scalar(select(func.count(DropshipperTopupRequest.id)).where(*conds)) or 0)
    rows = (
        await db.execute(
            select(DropshipperTopupRequest, DropshipperProfile, User, DropshipperStore.slug)
            .join(
                DropshipperProfile,
                DropshipperProfile.user_id == DropshipperTopupRequest.dropshipper_id,
            )
            .join(User, User.id == DropshipperTopupRequest.dropshipper_id)
            .outerjoin(
                DropshipperStore,
                DropshipperStore.dropshipper_id == DropshipperTopupRequest.dropshipper_id,
            )
            .where(*conds)
            .order_by(DropshipperTopupRequest.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    dup_keys = await find_duplicate_trx_keys(db)
    items = [
        AdminDropshipperTopupRead(
            **_topup_to_read(
                topup,
                has_duplicate_trx_id=(
                    topup.status != TopupRequestStatus.REJECTED.value
                    and (
                        topup.payment_method.strip().lower(),
                        normalize_trx_id(topup.transaction_id),
                    )
                    in dup_keys
                ),
            ).model_dump(),
            profile_id=profile.id,
            shop_name=profile.shop_name,
            shop_slug=profile.shop_slug,
            store_slug=store_slug or profile.shop_slug,
            shop_phone=profile.shop_phone,
            user_full_name=user.full_name,
        )
        for topup, profile, user, store_slug in rows
    ]
    return AdminDropshipperTopupListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
    )


async def admin_approve_topup(
    db: AsyncSession,
    topup_id: uuid.UUID,
    payload: AdminTopupApproveRequest,
    actor: User,
) -> DropshipperTopupRead:
    stmt = select(DropshipperTopupRequest).where(DropshipperTopupRequest.id == topup_id)
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    topup = (await db.execute(stmt)).scalar_one_or_none()
    if topup is None:
        raise NotFoundError("Top-up request not found")
    if topup.status != TopupRequestStatus.PENDING.value:
        raise ConflictError(f"Top-up request is already {topup.status}")

    profile = await _lock_profile_by_user(db, topup.dropshipper_id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    credit_tx = DropshipperWalletTransaction(
        dropshipper_id=topup.dropshipper_id,
        topup_id=topup.id,
        entry_type=WalletEntryType.CREDIT_TOPUP.value,
        amount=topup.amount,
        balance_bucket=WalletBucket.AVAILABLE.value,
        idempotency_key=f"topup:{topup.id}:approve",
        note=f"Wallet top-up approved (TrxID: {topup.transaction_id})",
        created_by=actor.id,
    )
    inserted = await _insert_ledger_tx(db, credit_tx)
    if not inserted:
        raise ConflictError("Top-up was already processed")

    profile.available_balance += topup.amount
    credit_tx.running_balance = profile.available_balance
    topup.status = TopupRequestStatus.APPROVED.value
    topup.admin_note = payload.admin_note.strip()
    topup.processed_by = actor.id
    topup.processed_at = datetime.now(UTC)

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_TOPUP_APPROVED,
        target_type="dropshipper_topup",
        target_id=topup.id,
        metadata={
            "dropshipper_id": str(topup.dropshipper_id),
            "amount": topup.amount,
            "transaction_id": topup.transaction_id,
        },
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=topup.dropshipper_id,
        event_type=AccountEventType.TOPUP_APPROVED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        amount=topup.amount,
        method=topup.payment_method,
        reference=topup.transaction_id,
        status=TopupRequestStatus.APPROVED.value,
        reason=topup.admin_note or None,
        metadata={"topup_id": str(topup.id)},
    )
    await db.commit()
    await db.refresh(topup)

    from app.services import dropship_notification_service

    await dropship_notification_service.notify_partner_event(
        db,
        profile=profile,
        user_id=topup.dropshipper_id,
        category="money_payouts",
        title=f"Wallet Top-Up Approved: ৳{topup.amount}",
        message=(
            f"Your top-up of ৳{topup.amount} (TrxID: {topup.transaction_id}) has been "
            f"approved. Available balance: ৳{profile.available_balance}."
        ),
        title_bn=f"ওয়ালেট টপ-আপ অনুমোদিত: ৳{topup.amount}",
        message_bn=(
            f"আপনার ৳{topup.amount} টপ-আপ (TrxID: {topup.transaction_id}) অনুমোদিত হয়েছে। "
            f"বর্তমান ব্যালেন্স: ৳{profile.available_balance}।"
        ),
        notif_type="dropshipper_topup",
        url="/dropshipper/wallet",
        is_money_event=True,
        commit=True,
    )
    await dropship_notification_service.publish_admin_dropshipping_badges(db)
    return _topup_to_read(topup)


async def admin_reject_topup(
    db: AsyncSession,
    topup_id: uuid.UUID,
    payload: AdminTopupRejectRequest,
    actor: User,
) -> DropshipperTopupRead:
    stmt = select(DropshipperTopupRequest).where(DropshipperTopupRequest.id == topup_id)
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    topup = (await db.execute(stmt)).scalar_one_or_none()
    if topup is None:
        raise NotFoundError("Top-up request not found")
    if topup.status != TopupRequestStatus.PENDING.value:
        raise ConflictError(f"Top-up request is already {topup.status}")

    topup.status = TopupRequestStatus.REJECTED.value
    topup.admin_note = payload.reason.strip()
    topup.processed_by = actor.id
    topup.processed_at = datetime.now(UTC)

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_TOPUP_REJECTED,
        target_type="dropshipper_topup",
        target_id=topup.id,
        metadata={
            "dropshipper_id": str(topup.dropshipper_id),
            "amount": topup.amount,
            "reason": topup.admin_note,
        },
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=topup.dropshipper_id,
        event_type=AccountEventType.TOPUP_REJECTED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        amount=topup.amount,
        method=topup.payment_method,
        reference=topup.transaction_id,
        status=TopupRequestStatus.REJECTED.value,
        reason=topup.admin_note or None,
        metadata={"topup_id": str(topup.id)},
    )
    await db.commit()
    await db.refresh(topup)

    from app.services import dropship_notification_service

    partner_profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == topup.dropshipper_id)
    )
    await dropship_notification_service.notify_partner_event(
        db,
        profile=partner_profile,
        user_id=topup.dropshipper_id,
        category="money_payouts",
        title=f"Wallet Top-Up Rejected: ৳{topup.amount}",
        message=f"Your top-up of ৳{topup.amount} was rejected: {topup.admin_note}.",
        title_bn=f"ওয়ালেট টপ-আপ বাতিল: ৳{topup.amount}",
        message_bn=f"আপনার ৳{topup.amount} টপ-আপ বাতিল করা হয়েছে: {topup.admin_note}।",
        notif_type="dropshipper_topup",
        url="/dropshipper/wallet",
        is_money_event=True,
        commit=True,
    )
    await dropship_notification_service.publish_admin_dropshipping_badges(db)
    return _topup_to_read(topup)


async def admin_adjust_wallet(
    db: AsyncSession,
    profile_id: uuid.UUID,
    payload: AdminWalletAdjustRequest,
    actor: User,
) -> DropshipperProfileRead:
    profile = await _lock_profile_by_id(db, profile_id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    adj_tx = DropshipperWalletTransaction(
        dropshipper_id=profile.user_id,
        entry_type=WalletEntryType.ADMIN_ADJUSTMENT.value,
        amount=payload.amount,
        balance_bucket=WalletBucket.AVAILABLE.value,
        idempotency_key=f"admin_adjust:{uuid.uuid4()}",
        note=payload.reason.strip(),
        created_by=actor.id,
    )
    await _insert_ledger_tx(db, adj_tx)
    profile.available_balance += payload.amount
    adj_tx.running_balance = profile.available_balance

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.DROPSHIPPER_WALLET_ADJUSTED,
        target_type="dropshipper_profile",
        target_id=profile.id,
        metadata={
            "dropshipper_id": str(profile.user_id),
            "amount": payload.amount,
            "reason": payload.reason.strip(),
            "new_available_balance": profile.available_balance,
        },
    )
    sign = "+" if payload.amount > 0 else ""
    await notification_service.create_dropshipper_notification(
        db,
        profile.user_id,
        title=f"Wallet Adjusted: {sign}৳{payload.amount}",
        message=(
            f"Admin adjusted your wallet by {sign}৳{payload.amount} ({payload.reason.strip()})."
        ),
        title_bn=f"ওয়ালেট অ্যাডজাস্টমেন্ট: {sign}৳{payload.amount}",
        message_bn=(
            f"অ্যাডমিন আপনার ওয়ালেটে {sign}৳{payload.amount} অ্যাডজাস্ট করেছেন ({payload.reason.strip()})।"
        ),
        notif_type="dropshipper_wallet",
        url="/dropshipper/wallet",
        commit=False,
    )
    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=profile.user_id,
        event_type=AccountEventType.WALLET_ADJUSTED,
        actor_type=AccountEventActorType.ADMIN,
        actor_user_id=actor.id,
        amount=payload.amount,
        status="adjusted",
        reason=payload.reason.strip(),
        metadata={"new_available_balance": profile.available_balance},
    )
    await db.commit()
    await db.refresh(profile)
    return dropshipping_service._profile_read(profile)


# ---------------------------------------------------------------------------
# Phase 2 (F5): Partner Cancel, Order Breakdown, Statement Export, Overview & Reconciliation
# ---------------------------------------------------------------------------


async def cancel_my_payout(
    db: AsyncSession,
    user: User,
    payout_id: uuid.UUID,
    *,
    reason: str = "Cancelled by partner before cutoff",
    now: datetime | None = None,
) -> DropshipperPayoutRead:
    """Allow a partner to cancel their own pending payout strictly before its cutoff time."""
    stmt = select(DropshipperPayoutRequest).where(
        DropshipperPayoutRequest.id == payout_id,
        DropshipperPayoutRequest.dropshipper_id == user.id,
    )
    if not _is_sqlite(db):
        stmt = stmt.with_for_update()
    payout = (await db.execute(stmt)).scalar_one_or_none()
    if payout is None:
        raise NotFoundError("Payout request not found")
    if payout.status != PayoutRequestStatus.PENDING.value:
        raise ConflictError(f"Payout request is already {payout.status}")

    settings = await _get_settings(db)
    current_utc = _utc_aware(now) if now is not None else datetime.now(UTC)
    if not dropship_payout_schedule_service.can_partner_cancel_payout(
        payout, settings, now=current_utc
    ):
        raise UnprocessableError(
            "Payout cutoff time has passed; this request can no longer be cancelled.",
            code="payout_cutoff_passed",
        )

    profile = await _lock_profile_by_user(db, user.id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    clean_reason = (reason or "Cancelled by partner before cutoff").strip()[:300]
    refund_tx = DropshipperWalletTransaction(
        dropshipper_id=user.id,
        payout_id=payout.id,
        entry_type=WalletEntryType.WITHDRAWAL_REFUND.value,
        amount=payout.amount,
        balance_bucket=WalletBucket.AVAILABLE.value,
        idempotency_key=f"payout:{payout.id}:partner_cancel",
        note=f"Payout cancelled by partner: {clean_reason}",
        created_by=user.id,
    )
    inserted = await _insert_ledger_tx(db, refund_tx)
    if not inserted:
        raise ConflictError("Payout was already cancelled")

    profile.locked_withdrawal_balance = max(0, profile.locked_withdrawal_balance - payout.amount)
    profile.available_balance += payout.amount
    refund_tx.running_balance = profile.available_balance

    payout.status = PayoutRequestStatus.REJECTED.value
    payout.cancelled_at = current_utc
    payout.cancel_reason = clean_reason
    payout.admin_note = clean_reason
    payout.processed_at = current_utc

    await dropship_history_service.record_account_event(
        db,
        dropshipper_id=user.id,
        event_type=AccountEventType.PAYOUT_REJECTED,
        actor_type=AccountEventActorType.PARTNER,
        actor_user_id=user.id,
        amount=payout.amount,
        method=payout.payout_method,
        status=PayoutRequestStatus.REJECTED.value,
        reason=clean_reason,
        metadata={"payout_id": str(payout.id), "cancelled_by_partner": True},
    )
    await db.commit()
    await db.refresh(payout)
    return _payout_to_read(payout, settings=settings, now=current_utc)


async def get_transaction_order_breakdown(
    db: AsyncSession,
    user: User,
    tx_id: uuid.UUID,
) -> WalletOrderBreakdownRead:
    """Return partner-safe per-order profit calculation breakdown for a wallet ledger row."""
    tx = await db.scalar(
        select(DropshipperWalletTransaction).where(
            DropshipperWalletTransaction.id == tx_id,
            DropshipperWalletTransaction.dropshipper_id == user.id,
        )
    )
    if tx is None:
        raise NotFoundError("Wallet transaction not found")
    if tx.order_id is None:
        raise UnprocessableError("This ledger entry is not linked to an order")

    order = await db.scalar(
        select(Order).where(Order.id == tx.order_id, Order.dropshipper_id == user.id)
    )
    if order is None:
        raise NotFoundError("Linked order not found")

    return WalletOrderBreakdownRead(
        transaction_id=tx.id,
        order_id=order.id,
        order_number=order.number,
        order_status=order.status,
        selling_subtotal=int(order.subtotal or 0),
        wholesale_subtotal=int(order.dropship_wholesale_total or 0),
        shipping=int(order.shipping or 0),
        platform_fee=int(order.dropship_platform_fee or 0),
        packaging_fee=0,
        net_profit=int(order.dropship_profit_amount or 0),
        delivered_at=order.delivered_at,
        returned_at=order.returned_at,
        created_at=order.created_at,
    )


async def export_partner_statement_xlsx(
    db: AsyncSession,
    user: User,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
) -> bytes:
    """Export a partner's wallet ledger statement as an XLSX workbook (Asia/Dhaka timestamps)."""
    import io

    from openpyxl import Workbook

    from app.services.dropship_payout_schedule_service import DHAKA_TZ

    conds: list[Any] = [DropshipperWalletTransaction.dropshipper_id == user.id]
    if date_from:
        try:
            start_dt = datetime.fromisoformat(f"{date_from.strip()}T00:00:00").replace(
                tzinfo=DHAKA_TZ
            )
            conds.append(DropshipperWalletTransaction.created_at >= start_dt.astimezone(UTC))
        except ValueError:
            pass
    if date_to:
        try:
            end_dt = datetime.fromisoformat(f"{date_to.strip()}T23:59:59").replace(tzinfo=DHAKA_TZ)
            conds.append(DropshipperWalletTransaction.created_at <= end_dt.astimezone(UTC))
        except ValueError:
            pass

    rows = (
        await db.execute(
            select(DropshipperWalletTransaction, Order.number)
            .outerjoin(Order, Order.id == DropshipperWalletTransaction.order_id)
            .where(*conds)
            .order_by(DropshipperWalletTransaction.created_at.desc())
            .limit(5000)
        )
    ).all()

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Wallet Statement"
    ws.append(
        [
            "Date (Asia/Dhaka)",
            "Type",
            "Bucket",
            "Order #",
            "Amount (BDT)",
            "Running Balance (BDT)",
            "Note",
        ]
    )
    for tx, order_number in rows:
        created_dhaka = _utc_aware(tx.created_at).astimezone(DHAKA_TZ).strftime("%Y-%m-%d %H:%M")
        ws.append(
            [
                created_dhaka,
                tx.entry_type,
                tx.balance_bucket,
                order_number or "",
                tx.amount,
                tx.running_balance if tx.running_balance is not None else "",
                tx.note,
            ]
        )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def admin_payouts_overview(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> AdminPayoutRunOverviewRead:
    """Admin overview of total wallet liabilities, next payout run totals, and overdue requests."""
    settings = await _get_settings(db)
    current_utc = _utc_aware(now) if now is not None else datetime.now(UTC)
    sched = dropship_payout_schedule_service.compute_next_payout_schedule(settings, now=current_utc)
    today_dhaka_str = (
        current_utc.astimezone(dropship_payout_schedule_service.DHAKA_TZ).date().isoformat()
    )

    sums = (
        await db.execute(
            select(
                func.coalesce(func.sum(DropshipperProfile.pending_balance), 0),
                func.coalesce(func.sum(DropshipperProfile.available_balance), 0),
                func.coalesce(func.sum(DropshipperProfile.locked_withdrawal_balance), 0),
            )
        )
    ).one()
    total_pending = int(sums[0] or 0)
    total_available = int(sums[1] or 0)
    total_locked = int(sums[2] or 0)

    pending_payouts = (
        await db.scalars(
            select(DropshipperPayoutRequest).where(
                DropshipperPayoutRequest.status == PayoutRequestStatus.PENDING.value
            )
        )
    ).all()

    next_run_count = 0
    next_run_total = 0
    overdue_count = 0
    overdue_total = 0
    by_date: dict[str, list[int]] = {}

    for p in pending_payouts:
        sdate = p.scheduled_payout_date or sched.next_payout_date
        if sdate not in by_date:
            by_date[sdate] = [0, 0]
        by_date[sdate][0] += 1
        by_date[sdate][1] += int(p.amount)

        if sdate == sched.next_payout_date:
            next_run_count += 1
            next_run_total += int(p.amount)
        elif sdate < today_dhaka_str:
            overdue_count += 1
            overdue_total += int(p.amount)

    upcoming_runs = [
        AdminPayoutRunDaySummary(
            scheduled_date=d,
            pending_count=vals[0],
            pending_total=vals[1],
        )
        for d, vals in sorted(by_date.items())
    ]

    return AdminPayoutRunOverviewRead(
        total_pending_liability=total_pending,
        total_available_liability=total_available,
        total_locked_liability=total_locked,
        total_liability=total_pending + total_available + total_locked,
        next_payout_date=sched.next_payout_date,
        next_payout_cutoff_at=sched.cutoff_at,
        next_run_count=next_run_count,
        next_run_total=next_run_total,
        overdue_count=overdue_count,
        overdue_total=overdue_total,
        upcoming_runs=upcoming_runs,
    )


def compute_ledger_bucket_totals(
    txs: list[DropshipperWalletTransaction],
) -> tuple[int, int, int]:
    """Replay append-only ledger rows into (pending, available, locked) bucket totals."""
    pending = 0
    available = 0
    locked = 0
    for tx in txs:
        et = tx.entry_type
        amt = int(tx.amount)
        if et == WalletEntryType.CREDIT_PENDING.value:
            pending += amt
        elif et == WalletEntryType.UNLOCK_AVAILABLE.value:
            pending -= amt
            available += amt
        elif et == WalletEntryType.DEBIT_RTO.value:
            if tx.balance_bucket == WalletBucket.PENDING.value:
                pending += amt
            else:
                available += amt
        elif et == WalletEntryType.DEBIT_WITHDRAWAL_LOCK.value:
            available += amt  # amt is negative (-A)
            locked -= amt  # -(-A) = +A
        elif et == WalletEntryType.WITHDRAWAL_PAID.value:
            locked += amt  # amt is negative (-A)
        elif et == WalletEntryType.WITHDRAWAL_REFUND.value:
            locked -= amt  # amt is positive (+A)
            available += amt
        else:
            # CREDIT_TOPUP, ADMIN_ADJUSTMENT, SUBSCRIPTION_PAYMENT
            available += amt
    return pending, available, locked


async def reconcile_all_wallets(
    db: AsyncSession,
    *,
    notify_on_mismatch: bool = True,
) -> WalletReconciliationReportRead:
    """Compare stored profile balances against append-only ledger sums and alert admin on drift."""
    profiles = list((await db.scalars(select(DropshipperProfile))).all())
    mismatches: list[WalletReconciliationMismatch] = []

    for profile in profiles:
        txs = list(
            (
                await db.scalars(
                    select(DropshipperWalletTransaction)
                    .where(DropshipperWalletTransaction.dropshipper_id == profile.user_id)
                    .order_by(DropshipperWalletTransaction.created_at.asc())
                )
            ).all()
        )
        # Skip legacy profiles with zero ledger rows and zero stored balances
        if (
            not txs
            and profile.pending_balance == 0
            and profile.available_balance == 0
            and profile.locked_withdrawal_balance == 0
        ):
            continue

        l_pending, l_available, l_locked = compute_ledger_bucket_totals(txs)
        if (
            profile.pending_balance != l_pending
            or profile.available_balance != l_available
            or profile.locked_withdrawal_balance != l_locked
        ):
            mismatches.append(
                WalletReconciliationMismatch(
                    dropshipper_id=profile.user_id,
                    shop_name=profile.shop_name,
                    stored_pending=profile.pending_balance,
                    ledger_pending=l_pending,
                    stored_available=profile.available_balance,
                    ledger_available=l_available,
                    stored_locked=profile.locked_withdrawal_balance,
                    ledger_locked=l_locked,
                )
            )

    if mismatches and notify_on_mismatch:
        from app.services import dropship_notification_service

        await dropship_notification_service.notify_admin_dropship_event(
            db,
            event_type="wallet_reconciliation_mismatch",
            title=f"Wallet Ledger Reconciliation Alert: {len(mismatches)} mismatch(es)",
            body=(
                f"Daily wallet reconciliation detected {len(mismatches)} partner wallet(s) "
                "whose stored balance differs from the append-only ledger."
            ),
            telegram_lines=[
                f"Mismatched wallets: {len(mismatches)} / {len(profiles)}",
                *[
                    f"- {m.shop_name}: avail {m.stored_available} vs ledger {m.ledger_available}"
                    for m in mismatches[:5]
                ],
            ],
            admin_path="/admin/dropshipping/payouts",
            entity_id=f"reconcile-{datetime.now(UTC).strftime('%Y%m%d')}",
        )

    return WalletReconciliationReportRead(
        checked_partners=len(profiles),
        mismatches_count=len(mismatches),
        mismatches=mismatches,
    )
