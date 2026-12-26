"""Service layer for the Admin Dropshipper Management Console (KPIs, tabs, reports, .xlsx)."""

from __future__ import annotations

import json
import math
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from typing import Any, Literal
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from sqlalchemy import desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, UnprocessableError
from app.models.dropshipper_subscription import (
    DropshipperAccountEvent,
    DropshipperPlan,
    DropshipperPlanPaymentRequest,
    DropshipperSubscription,
    DropshipperSubscriptionPeriod,
    PlanPaymentStatus,
    SubscriptionPeriodStatus,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperAdminNote,
    DropshipperPayoutMethod,
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTopupRequest,
    DropshipperWalletTransaction,
    DropshippingSettings,
    PayoutRequestStatus,
    TopupRequestStatus,
    WalletEntryType,
)
from app.models.order import Order, OrderItem, OrderOrigin, OrderStatus
from app.models.product import Product
from app.models.user import User
from app.schemas.admin_dropshipper_console import (
    AdminConsoleOverviewRead,
    AdminEventListResponse,
    AdminGrantPlanPayload,
    AdminSubscriptionListResponse,
    AdminSubscriptionRowRead,
    AdminSubscriptionsOverviewRead,
    AdminWalletAdjustmentListResponse,
    AdminWalletAdjustmentRow,
    InventoryDemandListResponse,
    InventoryDemandRow,
    MonthlyRevenuePoint,
    PartnerAccountEventRead,
    PartnerAdminNoteListResponse,
    PartnerAdminNoteRead,
    PartnerOrderItemRow,
    PartnerOrdersMetricsRead,
    PartnerOrdersTabResponse,
    PartnerPayoutSummaryRow,
    PartnerPerformanceListResponse,
    PartnerPerformanceRow,
    PartnerSavedPayoutMethodRow,
    PartnerSubscriptionPaymentRow,
    PartnerSubscriptionTabResponse,
    PartnerTopupSummaryRow,
    PartnerWalletEntryRead,
    PartnerWalletTabResponse,
    SubscriptionHistoryItemRead,
)
from app.services import audit_service

DHAKA_TZ = ZoneInfo("Asia/Dhaka")
_FORMULA_PREFIXES = ("=", "+", "-", "@")
_MAX_EXPORT_ROWS = 10_000


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _fmt_dhaka(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return _utc(dt).astimezone(DHAKA_TZ).strftime("%Y-%m-%d %H:%M")


def _safe_cell(value: object) -> object:
    if isinstance(value, str) and value[:1] in _FORMULA_PREFIXES:
        return "'" + value
    if isinstance(value, datetime):
        return _fmt_dhaka(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def _build_xlsx(
    sheet_title: str, headers: Sequence[str], rows: Sequence[Sequence[object]]
) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_title[:31]
    ws.append([_safe_cell(h) for h in headers])
    for row in rows[:_MAX_EXPORT_ROWS]:
        ws.append([_safe_cell(v) for v in row])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _rate(num: int, den: int) -> float:
    return round((num / den) * 100.0, 2) if den > 0 else 0.0


def _days_remaining(end_dt: datetime | None, now_dt: datetime) -> int | None:
    if end_dt is None:
        return None
    diff = (_utc(end_dt) - now_dt).total_seconds()
    return max(0, math.ceil(diff / 86400.0)) if diff > 0 else 0


def _effective_sub_status(sub: DropshipperSubscription | None, now_dt: datetime) -> str:
    if sub is None:
        return "active"
    if sub.order_hold_active:
        return "hold"
    if sub.status == SubscriptionStatus.EXPIRED.value:
        return "expired"
    if sub.status == SubscriptionStatus.GRACE.value:
        return "grace"
    if sub.current_period_end is not None and _utc(sub.current_period_end) <= now_dt:
        if sub.grace_ends_at is not None and _utc(sub.grace_ends_at) > now_dt:
            return "grace"
        return "expired"
    return "active"


def _source_bucket(order: Order) -> Literal["storefront", "offline", "external"]:
    if order.fulfillment_owner == "partner" or order.partner_fulfillment_status == "self_fulfilled":
        return "external"
    if order.origin == OrderOrigin.OFFLINE.value:
        return "offline"
    return "storefront"


async def record_account_event(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID,
    event_type: str,
    summary: str,
    actor_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> DropshipperAccountEvent:
    ev = DropshipperAccountEvent(
        dropshipper_id=dropshipper_id,
        event_type=event_type[:64],
        actor_type="admin" if actor_id is not None else "system",
        actor_user_id=actor_id,
        reason=summary[:500],
        event_metadata=dict(details or {}),
        occurred_at=datetime.now(UTC),
    )
    db.add(ev)
    return ev


async def _get_profile_or_404(db: AsyncSession, profile_id: uuid.UUID) -> DropshipperProfile:
    profile = await db.get(DropshipperProfile, profile_id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found.")
    return profile


# ---------------------------------------------------------------------------
# 1. Overview Dashboard KPIs
# ---------------------------------------------------------------------------


async def get_console_overview(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> AdminConsoleOverviewRead:
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    dhaka_start = now_dt.astimezone(DHAKA_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    today_utc = dhaka_start.astimezone(UTC)
    soon_7d = now_dt + timedelta(days=7)

    settings_row = await db.get(DropshippingSettings, 1)
    enabled = bool(settings_row.enabled) if settings_row else True

    profiles = list((await db.scalars(select(DropshipperProfile))).all())
    by_status: dict[str, int] = defaultdict(int)
    pending_bal = available_bal = locked_bal = 0
    for p in profiles:
        by_status[p.status] += 1
        pending_bal += int(p.pending_balance or 0)
        available_bal += int(p.available_balance or 0)
        locked_bal += int(p.locked_withdrawal_balance or 0)

    pending_payouts = int(
        await db.scalar(
            select(func.count(DropshipperPayoutRequest.id)).where(
                DropshipperPayoutRequest.status == PayoutRequestStatus.PENDING.value
            )
        )
        or 0
    )
    pending_topups = int(
        await db.scalar(
            select(func.count(DropshipperTopupRequest.id)).where(
                DropshipperTopupRequest.status == TopupRequestStatus.PENDING.value
            )
        )
        or 0
    )
    pending_plan_payments = int(
        await db.scalar(
            select(func.count(DropshipperPlanPaymentRequest.id)).where(
                DropshipperPlanPaymentRequest.status == PlanPaymentStatus.PENDING.value
            )
        )
        or 0
    )

    orders_awaiting_partner = int(
        await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id.is_not(None),
                Order.partner_fulfillment_status == "pending_partner",
                Order.status == OrderStatus.NEW.value,
            )
        )
        or 0
    )

    today_ds_orders = list(
        (
            await db.scalars(
                select(Order).where(
                    Order.dropshipper_id.is_not(None),
                    Order.created_at >= today_utc,
                    Order.status.not_in((OrderStatus.CANCELLED.value, OrderStatus.RETURNED.value)),
                )
            )
        ).all()
    )
    today_dropship_orders = len(today_ds_orders)
    today_dropship_revenue = sum(int(o.total or 0) for o in today_ds_orders)

    total_dropship_orders = int(
        await db.scalar(select(func.count(Order.id)).where(Order.dropshipper_id.is_not(None))) or 0
    )
    rto_orders_count = int(
        await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id.is_not(None),
                Order.status == OrderStatus.RETURNED.value,
            )
        )
        or 0
    )

    subs = list((await db.scalars(select(DropshipperSubscription))).all())
    partners_on_hold = sum(1 for s in subs if s.order_hold_active)
    expiring_7d = sum(
        1
        for s in subs
        if s.current_period_end is not None
        and now_dt < _utc(s.current_period_end) <= soon_7d
        and not s.order_hold_active
    )

    catalog_count = int(
        await db.scalar(
            select(func.count(Product.id)).where(
                Product.allow_dropshipping.is_(True),
                Product.published.is_(True),
            )
        )
        or 0
    )

    return AdminConsoleOverviewRead(
        enabled=enabled,
        total_partners=len(profiles),
        pending_count=by_status[DropshipperStatus.PENDING.value],
        approved_count=by_status[DropshipperStatus.APPROVED.value],
        rejected_count=by_status[DropshipperStatus.REJECTED.value],
        suspended_count=by_status[DropshipperStatus.SUSPENDED.value],
        partners_on_hold=partners_on_hold,
        pending_payouts_count=pending_payouts,
        pending_topups_count=pending_topups,
        pending_plan_payments_count=pending_plan_payments,
        orders_awaiting_partner=orders_awaiting_partner,
        today_dropship_orders=today_dropship_orders,
        today_dropship_revenue=today_dropship_revenue,
        rto_orders_count=rto_orders_count,
        total_dropship_orders=total_dropship_orders,
        rto_rate=_rate(rto_orders_count, total_dropship_orders),
        total_pending_balance=pending_bal,
        total_available_balance=available_bal,
        total_locked_balance=locked_bal,
        subscriptions_expiring_7d=expiring_7d,
        catalog_products_count=catalog_count,
    )


# ---------------------------------------------------------------------------
# 2. Subscriptions Overview, Paginated Directory & .xlsx Export
# ---------------------------------------------------------------------------


async def get_subscriptions_overview(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> AdminSubscriptionsOverviewRead:
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    dhaka_now = now_dt.astimezone(DHAKA_TZ)
    month_start_utc = dhaka_now.replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    ).astimezone(UTC)

    plans = {p.id: p for p in (await db.scalars(select(DropshipperPlan))).all()}
    subs = list((await db.scalars(select(DropshipperSubscription))).all())

    active_paid_by_plan: dict[str, int] = defaultdict(int)
    active_paid_total = 0
    expired_count = grace_count = on_hold_count = 0
    mrr_estimate = 0

    for s in subs:
        plan = plans.get(s.plan_id)
        if plan is None:
            continue
        eff = _effective_sub_status(s, now_dt)
        if eff == "hold":
            on_hold_count += 1
        elif eff == "grace":
            grace_count += 1
        elif eff == "expired":
            expired_count += 1
        elif plan.monthly_price > 0 or plan.yearly_price > 0:
            active_paid_total += 1
            active_paid_by_plan[plan.slug] += 1
            if s.billing_cycle == "yearly" and plan.yearly_price > 0:
                mrr_estimate += round(plan.yearly_price / 12)
            else:
                mrr_estimate += int(plan.monthly_price)

    # New vs renewals this month from periods + approved payment requests
    periods = list((await db.scalars(select(DropshipperSubscriptionPeriod))).all())
    prior_partners_before_month: set[uuid.UUID] = {
        p.dropshipper_id for p in periods if _utc(p.period_start) < month_start_utc
    }
    new_this_month = 0
    renewals_this_month = 0
    seen_this_month: set[uuid.UUID] = set()
    for p in sorted(periods, key=lambda x: _utc(x.period_start)):
        if _utc(p.period_start) >= month_start_utc:
            if (
                p.dropshipper_id in prior_partners_before_month
                or p.dropshipper_id in seen_this_month
            ):
                renewals_this_month += 1
            else:
                new_this_month += 1
            seen_this_month.add(p.dropshipper_id)

    # Monthly revenue from approved plan payment requests + wallet subscription payments
    rev_manual: dict[str, int] = defaultdict(int)
    rev_wallet: dict[str, int] = defaultdict(int)

    approved_reqs = list(
        (
            await db.scalars(
                select(DropshipperPlanPaymentRequest).where(
                    DropshipperPlanPaymentRequest.status == PlanPaymentStatus.APPROVED.value
                )
            )
        ).all()
    )
    for req in approved_reqs:
        ts = _utc(req.processed_at or req.created_at).astimezone(DHAKA_TZ)
        rev_manual[ts.strftime("%Y-%m")] += int(req.amount or 0)

    wallet_sub_txs = list(
        (
            await db.scalars(
                select(DropshipperWalletTransaction).where(
                    DropshipperWalletTransaction.entry_type
                    == WalletEntryType.SUBSCRIPTION_PAYMENT.value
                )
            )
        ).all()
    )
    for tx in wallet_sub_txs:
        ts = _utc(tx.created_at).astimezone(DHAKA_TZ)
        rev_wallet[ts.strftime("%Y-%m")] += abs(int(tx.amount or 0))

    all_months = sorted(set(rev_manual.keys()) | set(rev_wallet.keys()), reverse=True)[:12]
    revenue_by_month = [
        MonthlyRevenuePoint(
            month=m,
            manual_payments=rev_manual[m],
            wallet_payments=rev_wallet[m],
            total=rev_manual[m] + rev_wallet[m],
        )
        for m in reversed(all_months)
    ]

    return AdminSubscriptionsOverviewRead(
        active_paid_total=active_paid_total,
        active_paid_by_plan=dict(active_paid_by_plan),
        new_this_month=new_this_month,
        renewals_this_month=renewals_this_month,
        expired_count=expired_count,
        grace_count=grace_count,
        on_hold_count=on_hold_count,
        mrr_estimate=mrr_estimate,
        revenue_by_month=revenue_by_month,
    )


async def _collect_subscription_rows(
    db: AsyncSession,
    *,
    plan: str | None = None,
    status: str | None = None,
    expiring_in_days: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    sort_by: str = "period_end",
    sort_dir: str = "asc",
    now: datetime | None = None,
) -> list[AdminSubscriptionRowRead]:
    now_dt = _utc(now) if now is not None else datetime.now(UTC)

    profiles = list((await db.scalars(select(DropshipperProfile))).all())
    plans_by_id = {p.id: p for p in (await db.scalars(select(DropshipperPlan))).all()}
    starter_plan = next((p for p in plans_by_id.values() if p.slug == "starter"), None)
    subs_by_user = {
        s.dropshipper_id: s for s in (await db.scalars(select(DropshipperSubscription))).all()
    }

    # Latest approved payment per dropshipper (single query, zero N+1)
    approved_reqs = list(
        (
            await db.scalars(
                select(DropshipperPlanPaymentRequest)
                .where(DropshipperPlanPaymentRequest.status == PlanPaymentStatus.APPROVED.value)
                .order_by(desc(DropshipperPlanPaymentRequest.created_at))
            )
        ).all()
    )
    last_pay_by_user: dict[uuid.UUID, DropshipperPlanPaymentRequest] = {}
    for req in approved_reqs:
        if req.dropshipper_id not in last_pay_by_user:
            last_pay_by_user[req.dropshipper_id] = req

    q_norm = (q or "").strip().lower()
    rows: list[AdminSubscriptionRowRead] = []
    for prof in profiles:
        if q_norm and (
            q_norm not in (prof.shop_name or "").lower()
            and q_norm not in (prof.shop_phone or "").lower()
            and q_norm not in (prof.shop_slug or "").lower()
        ):
            continue

        sub = subs_by_user.get(prof.user_id)
        p_obj = plans_by_id.get(sub.plan_id) if sub is not None else starter_plan
        plan_slug = p_obj.slug if p_obj else "starter"
        plan_name = p_obj.name if p_obj else "Starter"
        eff_status = _effective_sub_status(sub, now_dt)
        period_end = sub.current_period_end if sub else None
        days_left = _days_remaining(period_end, now_dt)

        if plan and plan != "all" and plan_slug != plan:
            continue
        if status and status != "all" and eff_status != status:
            continue
        if expiring_in_days is not None and expiring_in_days > 0:
            if period_end is None:
                continue
            cutoff = now_dt + timedelta(days=expiring_in_days)
            if not (now_dt <= _utc(period_end) <= cutoff):
                continue
        if date_from is not None and (
            period_end is None or _utc(period_end).astimezone(DHAKA_TZ).date() < date_from
        ):
            continue
        if date_to is not None and (
            period_end is None or _utc(period_end).astimezone(DHAKA_TZ).date() > date_to
        ):
            continue

        lp = last_pay_by_user.get(prof.user_id)
        rows.append(
            AdminSubscriptionRowRead(
                profile_id=prof.id,
                dropshipper_id=prof.user_id,
                shop_name=prof.shop_name,
                shop_phone=prof.shop_phone,
                partner_status=prof.status,
                plan_slug=plan_slug,
                plan_name=plan_name,
                billing_cycle=sub.billing_cycle if sub else "monthly",
                status=eff_status,
                order_hold_active=bool(sub.order_hold_active) if sub else False,
                auto_renew=bool(sub.auto_renew) if sub else False,
                current_period_start=sub.current_period_start if sub else None,
                current_period_end=period_end,
                days_remaining=days_left,
                last_payment_at=(lp.processed_at or lp.created_at) if lp else None,
                last_payment_amount=lp.amount if lp else None,
                last_payment_method=lp.payment_method if lp else None,
                last_payment_trx=lp.transaction_id if lp else None,
            )
        )

    reverse = sort_dir.lower() == "desc"

    def _sort_key(row: AdminSubscriptionRowRead) -> tuple[int, Any]:
        if sort_by == "shop_name":
            return (0, row.shop_name.lower())
        if sort_by == "plan":
            return (0, row.plan_slug)
        if sort_by == "status":
            return (0, row.status)
        if sort_by == "days_remaining":
            return (1 if row.days_remaining is None else 0, row.days_remaining or 999999)
        # Default: period_end (nulls last)
        return (
            1 if row.current_period_end is None else 0,
            _utc(row.current_period_end).timestamp() if row.current_period_end else 0.0,
        )

    rows.sort(key=_sort_key, reverse=reverse)
    return rows


async def list_subscriptions(
    db: AsyncSession,
    *,
    plan: str | None = None,
    status: str | None = None,
    expiring_in_days: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    sort_by: str = "period_end",
    sort_dir: str = "asc",
    page: int = 1,
    page_size: int = 25,
    now: datetime | None = None,
) -> AdminSubscriptionListResponse:
    rows = await _collect_subscription_rows(
        db,
        plan=plan,
        status=status,
        expiring_in_days=expiring_in_days,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
        now=now,
    )
    total = len(rows)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return AdminSubscriptionListResponse(
        items=rows[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_subscriptions_xlsx(
    db: AsyncSession,
    *,
    plan: str | None = None,
    status: str | None = None,
    expiring_in_days: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    sort_by: str = "period_end",
    sort_dir: str = "asc",
) -> bytes:
    rows = await _collect_subscription_rows(
        db,
        plan=plan,
        status=status,
        expiring_in_days=expiring_in_days,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    headers = (
        "Shop Name",
        "Phone",
        "Partner Status",
        "Plan",
        "Cycle",
        "Status",
        "Auto Renew",
        "Period Start (Dhaka)",
        "Period End (Dhaka)",
        "Days Remaining",
        "Last Payment Amount (BDT)",
        "Last Payment Method",
        "Last TrxID",
        "Last Payment Date (Dhaka)",
    )
    data = [
        (
            r.shop_name,
            r.shop_phone,
            r.partner_status,
            r.plan_name,
            r.billing_cycle,
            r.status,
            "Yes" if r.auto_renew else "No",
            r.current_period_start,
            r.current_period_end,
            r.days_remaining if r.days_remaining is not None else "",
            r.last_payment_amount if r.last_payment_amount is not None else "",
            r.last_payment_method or "",
            r.last_payment_trx or "",
            r.last_payment_at,
        )
        for r in rows
    ]
    return _build_xlsx("Subscriptions", headers, data)


# ---------------------------------------------------------------------------
# 3. Partner Detail Tabs (Orders, Subscription, Wallet, Events, Notes, Grant)
# ---------------------------------------------------------------------------


async def _collect_partner_orders(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
    source: str | None = None,
    q: str | None = None,
) -> tuple[DropshipperProfile, PartnerOrdersMetricsRead, list[PartnerOrderItemRow]]:
    profile = await _get_profile_or_404(db, profile_id)
    stmt = select(Order).where(Order.dropshipper_id == profile.user_id)
    if date_from is not None:
        start_utc = datetime(
            date_from.year, date_from.month, date_from.day, tzinfo=DHAKA_TZ
        ).astimezone(UTC)
        stmt = stmt.where(Order.created_at >= start_utc)
    if date_to is not None:
        end_utc = (
            datetime(date_to.year, date_to.month, date_to.day, tzinfo=DHAKA_TZ) + timedelta(days=1)
        ).astimezone(UTC)
        stmt = stmt.where(Order.created_at < end_utc)

    all_orders = list((await db.scalars(stmt.order_by(desc(Order.created_at)))).all())

    received = len(all_orders)
    confirmed = sum(
        1
        for o in all_orders
        if o.status
        in (
            OrderStatus.CONFIRMED.value,
            OrderStatus.PACKED.value,
            OrderStatus.SHIPPED.value,
            OrderStatus.DELIVERED.value,
        )
    )
    sent_to_implesia = sum(
        1 for o in all_orders if o.partner_fulfillment_status == "sent_to_implesia"
    )
    delivered = sum(1 for o in all_orders if o.status == OrderStatus.DELIVERED.value)
    cancelled = sum(1 for o in all_orders if o.status == OrderStatus.CANCELLED.value)
    returned = sum(1 for o in all_orders if o.status == OrderStatus.RETURNED.value)
    by_source: dict[str, int] = {"storefront": 0, "offline": 0, "external": 0}
    total_revenue = 0
    total_profit = 0
    for o in all_orders:
        by_source[_source_bucket(o)] += 1
        if o.status not in (OrderStatus.CANCELLED.value, OrderStatus.RETURNED.value):
            total_revenue += int(o.total or 0)
            total_profit += int(o.dropship_profit_amount or 0)

    metrics = PartnerOrdersMetricsRead(
        received=received,
        confirmed=confirmed,
        sent_to_implesia=sent_to_implesia,
        delivered=delivered,
        cancelled=cancelled,
        returned=returned,
        delivery_rate=_rate(delivered, received),
        cancel_rate=_rate(cancelled, received),
        rto_rate=_rate(returned, received),
        by_source=by_source,
        total_revenue=total_revenue,
        total_profit=total_profit,
    )

    q_norm = (q or "").strip().lower()
    filtered: list[PartnerOrderItemRow] = []
    for o in all_orders:
        bucket = _source_bucket(o)
        if status and status != "all" and o.status != status:
            continue
        if source and source != "all" and bucket != source:
            continue
        if q_norm and (
            q_norm not in (o.number or "").lower()
            and q_norm not in (o.customer_name or "").lower()
            and q_norm not in (o.phone or "").lower()
        ):
            continue
        filtered.append(
            PartnerOrderItemRow(
                id=o.id,
                number=o.number,
                status=o.status,
                partner_fulfillment_status=o.partner_fulfillment_status,
                origin=o.origin,
                source_bucket=bucket,
                customer_name=o.customer_name,
                phone=o.phone,
                total=int(o.total or 0),
                dropship_profit_amount=o.dropship_profit_amount,
                created_at=o.created_at,
            )
        )
    return profile, metrics, filtered


async def get_partner_orders_tab(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
    source: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PartnerOrdersTabResponse:
    _profile, metrics, filtered = await _collect_partner_orders(
        db,
        profile_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        source=source,
        q=q,
    )
    total = len(filtered)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return PartnerOrdersTabResponse(
        metrics=metrics,
        items=filtered[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_partner_orders_xlsx(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
    source: str | None = None,
    q: str | None = None,
) -> bytes:
    profile, _metrics, filtered = await _collect_partner_orders(
        db,
        profile_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        source=source,
        q=q,
    )
    headers = (
        "Order #",
        "Date (Dhaka)",
        "Source",
        "Order Status",
        "Partner Status",
        "Customer",
        "Phone",
        "Total (BDT)",
        "Partner Profit (BDT)",
    )
    data = [
        (
            o.number,
            o.created_at,
            o.source_bucket,
            o.status,
            o.partner_fulfillment_status or "",
            o.customer_name,
            o.phone,
            o.total,
            o.dropship_profit_amount if o.dropship_profit_amount is not None else "",
        )
        for o in filtered
    ]
    return _build_xlsx(f"{profile.shop_slug[:20]}-orders", headers, data)


async def get_partner_subscription_tab(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> PartnerSubscriptionTabResponse:
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    profile = await _get_profile_or_404(db, profile_id)

    plans_by_id = {p.id: p for p in (await db.scalars(select(DropshipperPlan))).all()}
    starter_plan = next((p for p in plans_by_id.values() if p.slug == "starter"), None)
    sub = await db.scalar(
        select(DropshipperSubscription).where(
            DropshipperSubscription.dropshipper_id == profile.user_id
        )
    )
    p_obj = plans_by_id.get(sub.plan_id) if sub else starter_plan
    plan_slug = p_obj.slug if p_obj else "starter"
    plan_name = p_obj.name if p_obj else "Starter"
    eff_status = _effective_sub_status(sub, now_dt)

    periods = list(
        (
            await db.scalars(
                select(DropshipperSubscriptionPeriod)
                .where(DropshipperSubscriptionPeriod.dropshipper_id == profile.user_id)
                .order_by(
                    desc(DropshipperSubscriptionPeriod.period_start),
                    desc(DropshipperSubscriptionPeriod.created_at),
                    desc(DropshipperSubscriptionPeriod.id),
                )
            )
        ).all()
    )
    payment_reqs = list(
        (
            await db.scalars(
                select(DropshipperPlanPaymentRequest)
                .where(DropshipperPlanPaymentRequest.dropshipper_id == profile.user_id)
                .order_by(desc(DropshipperPlanPaymentRequest.created_at))
            )
        ).all()
    )

    actor_ids = {p.approved_by for p in periods if p.approved_by is not None} | {
        r.processed_by for r in payment_reqs if r.processed_by is not None
    }
    actors: dict[uuid.UUID, str] = {}
    if actor_ids:
        for u in (await db.scalars(select(User).where(User.id.in_(actor_ids)))).all():
            actors[u.id] = u.full_name or u.email or str(u.id)

    history: list[SubscriptionHistoryItemRead] = []
    linked_refs = {p.payment_reference for p in periods if p.payment_reference}

    for per in periods:
        per_plan = plans_by_id.get(per.plan_id)
        history.append(
            SubscriptionHistoryItemRead(
                id=per.id,
                kind="period",
                plan_slug=per_plan.slug if per_plan else "unknown",
                plan_name=per_plan.name if per_plan else "Unknown",
                billing_cycle=per.billing_cycle,
                amount=int(per.amount or 0),
                source=per.payment_method,
                payment_method=per.payment_method,
                transaction_id=per.payment_reference or "",
                status=per.status,
                started_at=per.period_start,
                ends_at=per.period_end,
                created_at=per.created_at,
                approver_name=actors.get(per.approved_by) if per.approved_by else None,
                note=per.reason or "",
            )
        )

    for req in payment_reqs:
        if req.transaction_id and req.transaction_id in linked_refs:
            continue
        rp = plans_by_id.get(req.plan_id)
        history.append(
            SubscriptionHistoryItemRead(
                id=req.id,
                kind="payment_request",
                plan_slug=rp.slug if rp else "unknown",
                plan_name=rp.name if rp else "Unknown Plan",
                billing_cycle=req.billing_cycle,
                amount=int(req.amount or 0),
                source="manual_payment",
                payment_method=req.payment_method,
                transaction_id=req.transaction_id,
                status=req.status,
                started_at=req.processed_at,
                ends_at=None,
                created_at=req.created_at,
                approver_name=actors.get(req.processed_by) if req.processed_by else None,
                note=req.admin_note,
            )
        )

    history.sort(key=lambda h: _utc(h.created_at), reverse=True)

    return PartnerSubscriptionTabResponse(
        plan_slug=plan_slug,
        plan_name=plan_name,
        billing_cycle=sub.billing_cycle if sub else "monthly",
        status=eff_status,
        order_hold_active=bool(sub.order_hold_active) if sub else False,
        auto_renew=bool(sub.auto_renew) if sub else False,
        current_period_start=sub.current_period_start if sub else None,
        current_period_end=sub.current_period_end if sub else None,
        grace_ends_at=sub.grace_ends_at if sub else None,
        days_remaining=_days_remaining(sub.current_period_end if sub else None, now_dt),
        history=history,
    )


async def grant_partner_plan(
    db: AsyncSession,
    profile_id: uuid.UUID,
    payload: AdminGrantPlanPayload,
    *,
    actor: User,
) -> PartnerSubscriptionTabResponse:
    from app.services.dropship_subscription_service import enforce_plan_grant_policy

    enforce_plan_grant_policy(actor, payload.duration_days, payload.reason)
    profile = await _get_profile_or_404(db, profile_id)
    plan = await db.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == payload.plan_slug.strip().lower())
    )
    if plan is None:
        raise UnprocessableError(f"Unknown plan slug: {payload.plan_slug}")

    now_dt = datetime.now(UTC)
    ends_at = now_dt + timedelta(days=payload.duration_days)
    grace_ends_at = ends_at + timedelta(days=3)

    sub = await db.scalar(
        select(DropshipperSubscription).where(
            DropshipperSubscription.dropshipper_id == profile.user_id
        )
    )
    if sub is None:
        sub = DropshipperSubscription(
            dropshipper_id=profile.user_id,
            plan_id=plan.id,
            billing_cycle=payload.billing_cycle,
            status=SubscriptionStatus.ACTIVE.value,
            auto_renew=False,
            current_period_start=now_dt,
            current_period_end=ends_at,
            grace_ends_at=grace_ends_at,
            order_hold_active=False,
        )
        db.add(sub)
    else:
        sub.plan_id = plan.id
        sub.billing_cycle = payload.billing_cycle
        sub.status = SubscriptionStatus.ACTIVE.value
        sub.current_period_start = now_dt
        sub.current_period_end = ends_at
        sub.grace_ends_at = grace_ends_at
        sub.order_hold_active = False

    await db.execute(
        update(DropshipperSubscriptionPeriod)
        .where(
            DropshipperSubscriptionPeriod.dropshipper_id == profile.user_id,
            DropshipperSubscriptionPeriod.status == SubscriptionPeriodStatus.ACTIVE.value,
        )
        .values(status=SubscriptionPeriodStatus.SUPERSEDED.value)
    )
    db.add(
        DropshipperSubscriptionPeriod(
            dropshipper_id=profile.user_id,
            plan_id=plan.id,
            billing_cycle=payload.billing_cycle,
            amount=0,
            payment_method="admin_grant",
            payment_reference=None,
            period_start=now_dt,
            period_end=ends_at,
            status=SubscriptionPeriodStatus.ACTIVE.value,
            approved_by=actor.id,
            reason=payload.reason.strip(),
        )
    )
    await record_account_event(
        db,
        dropshipper_id=profile.user_id,
        event_type="plan_granted",
        actor_id=actor.id,
        summary=f"Admin granted {plan.name} ({payload.duration_days}d): {payload.reason.strip()}",
        details={
            "plan_slug": plan.slug,
            "duration_days": payload.duration_days,
            "reason": payload.reason.strip(),
        },
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action="dropshipper.plan_granted",
        target_type="dropshipper_profile",
        target_id=profile.id,
        metadata={
            "plan_slug": plan.slug,
            "billing_cycle": payload.billing_cycle,
            "duration_days": payload.duration_days,
            "reason": payload.reason.strip(),
        },
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_plan_changed(db, dropshipper_id=profile.user_id)
    await db.commit()
    return await get_partner_subscription_tab(db, profile_id)


async def get_partner_wallet_tab(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    limit: int = 50,
    entry_type: str | None = None,
) -> PartnerWalletTabResponse:
    profile = await _get_profile_or_404(db, profile_id)

    tx_where = [DropshipperWalletTransaction.dropshipper_id == profile.user_id]
    normalized_entry_type = (entry_type or "").strip().lower()
    if normalized_entry_type and normalized_entry_type != "all":
        tx_where.append(DropshipperWalletTransaction.entry_type == normalized_entry_type)

    ledger_total = int(
        await db.scalar(select(func.count(DropshipperWalletTransaction.id)).where(*tx_where)) or 0
    )
    txs = list(
        (
            await db.scalars(
                select(DropshipperWalletTransaction)
                .where(*tx_where)
                .order_by(desc(DropshipperWalletTransaction.created_at))
                .limit(limit)
            )
        ).all()
    )
    order_ids = {t.order_id for t in txs if t.order_id is not None}
    order_numbers: dict[uuid.UUID, str] = {}
    if order_ids:
        for oid, num in (
            await db.execute(select(Order.id, Order.number).where(Order.id.in_(order_ids)))
        ).all():
            order_numbers[oid] = num

    payouts = list(
        (
            await db.scalars(
                select(DropshipperPayoutRequest)
                .where(DropshipperPayoutRequest.dropshipper_id == profile.user_id)
                .order_by(desc(DropshipperPayoutRequest.created_at))
                .limit(limit)
            )
        ).all()
    )
    topups = list(
        (
            await db.scalars(
                select(DropshipperTopupRequest)
                .where(DropshipperTopupRequest.dropshipper_id == profile.user_id)
                .order_by(desc(DropshipperTopupRequest.created_at))
                .limit(limit)
            )
        ).all()
    )
    payout_events = list(
        (
            await db.scalars(
                select(DropshipperAccountEvent)
                .where(
                    DropshipperAccountEvent.dropshipper_id == profile.user_id,
                    DropshipperAccountEvent.event_type.in_(
                        ("payout_account_changed", "payout_account_change_requested")
                    ),
                )
                .order_by(desc(DropshipperAccountEvent.occurred_at))
                .limit(limit)
            )
        ).all()
    )

    plan_payment_rows = (
        await db.execute(
            select(DropshipperPlanPaymentRequest, DropshipperPlan.name)
            .outerjoin(DropshipperPlan, DropshipperPlan.id == DropshipperPlanPaymentRequest.plan_id)
            .where(DropshipperPlanPaymentRequest.dropshipper_id == profile.user_id)
            .order_by(desc(DropshipperPlanPaymentRequest.created_at))
            .limit(limit)
        )
    ).all()

    saved_methods = list(
        (
            await db.scalars(
                select(DropshipperPayoutMethod)
                .where(DropshipperPayoutMethod.dropshipper_id == profile.user_id)
                .order_by(
                    DropshipperPayoutMethod.is_default.desc(),
                    DropshipperPayoutMethod.created_at.desc(),
                )
            )
        ).all()
    )

    from app.services import dropship_wallet_service

    settings_row = await db.get(DropshippingSettings, 1)
    in_transit_count = await dropship_wallet_service.count_in_transit_dropship_orders(
        db, profile.user_id
    )
    _, rto_reserve_amount, withdrawable_balance = dropship_wallet_service.compute_rto_reserve(
        profile, settings_row, in_transit_count
    )

    return PartnerWalletTabResponse(
        pending_balance=int(profile.pending_balance or 0),
        available_balance=int(profile.available_balance or 0),
        locked_withdrawal_balance=int(profile.locked_withdrawal_balance or 0),
        total_earned=int(profile.total_earned or 0),
        total_withdrawn=int(profile.total_withdrawn or 0),
        in_transit_orders_count=in_transit_count,
        rto_reserve_amount=rto_reserve_amount,
        withdrawable_balance=withdrawable_balance,
        payout_method=profile.payout_method,
        payout_account_number=profile.payout_account_number,
        payout_account_name=profile.payout_account_name,
        bank_name=profile.bank_name,
        bank_branch=profile.bank_branch,
        saved_payout_methods=[
            PartnerSavedPayoutMethodRow(
                id=m.id,
                method=m.method,
                account_name=m.account_name,
                account_number=m.account_number,
                bank_name=m.bank_name,
                branch_name=m.branch_name,
                routing_number=m.routing_number,
                is_default=bool(m.is_default),
                is_verified=bool(m.is_verified),
            )
            for m in saved_methods
        ],
        ledger=[
            PartnerWalletEntryRead(
                id=t.id,
                entry_type=t.entry_type,
                bucket=t.balance_bucket,
                amount=int(t.amount or 0),
                balance_after=t.running_balance,
                order_number=order_numbers.get(t.order_id) if t.order_id else None,
                note=t.note,
                created_at=t.created_at,
            )
            for t in txs
        ],
        ledger_total=ledger_total,
        payouts=[
            PartnerPayoutSummaryRow(
                id=p.id,
                amount=int(p.amount or 0),
                status=p.status,
                payout_method=p.payout_method,
                payout_account_number=p.payout_account_number,
                bank_name=p.bank_name,
                bank_branch=p.bank_branch,
                routing_number=p.routing_number,
                transaction_id=p.transaction_id,
                admin_note=p.admin_note or "",
                created_at=p.created_at,
                processed_at=p.processed_at,
            )
            for p in payouts
        ],
        topups=[
            PartnerTopupSummaryRow(
                id=tp.id,
                amount=int(tp.amount or 0),
                status=tp.status,
                payment_method=tp.payment_method,
                sender_number=tp.sender_number or "",
                transaction_id=tp.transaction_id,
                admin_note=tp.admin_note or "",
                created_at=tp.created_at,
                processed_at=tp.processed_at,
            )
            for tp in topups
        ],
        subscription_payments=[
            PartnerSubscriptionPaymentRow(
                id=pp.id,
                plan_name=plan_name or "Plan",
                billing_cycle=pp.billing_cycle,
                amount=int(pp.amount or 0),
                payment_method=pp.payment_method,
                sender_number=pp.sender_number or "",
                transaction_id=pp.transaction_id or "",
                status=pp.status,
                admin_note=pp.admin_note or "",
                created_at=pp.created_at,
                processed_at=pp.processed_at,
            )
            for pp, plan_name in plan_payment_rows
        ],
        payout_account_changes=[
            PartnerAccountEventRead(
                id=ev.id,
                dropshipper_id=ev.dropshipper_id,
                shop_name=profile.shop_name,
                event_type=ev.event_type,
                summary=ev.reason or "",
                details=dict(ev.event_metadata or {}),
                created_at=ev.occurred_at,
            )
            for ev in payout_events
        ],
    )


def _parse_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


async def _collect_events(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID | None = None,
    event_type: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
) -> list[PartnerAccountEventRead]:
    stmt = select(DropshipperAccountEvent)
    if dropshipper_id is not None:
        stmt = stmt.where(DropshipperAccountEvent.dropshipper_id == dropshipper_id)
    if event_type and event_type != "all":
        if event_type.endswith("*"):
            stmt = stmt.where(DropshipperAccountEvent.event_type.like(f"{event_type[:-1]}%"))
        else:
            stmt = stmt.where(DropshipperAccountEvent.event_type == event_type)
    if date_from is not None:
        start_utc = datetime(
            date_from.year, date_from.month, date_from.day, tzinfo=DHAKA_TZ
        ).astimezone(UTC)
        stmt = stmt.where(DropshipperAccountEvent.occurred_at >= start_utc)
    if date_to is not None:
        end_utc = (
            datetime(date_to.year, date_to.month, date_to.day, tzinfo=DHAKA_TZ) + timedelta(days=1)
        ).astimezone(UTC)
        stmt = stmt.where(DropshipperAccountEvent.occurred_at < end_utc)

    rows = list((await db.scalars(stmt.order_by(desc(DropshipperAccountEvent.occurred_at)))).all())
    ds_ids = {r.dropshipper_id for r in rows}
    actor_ids = {r.actor_user_id for r in rows if r.actor_user_id is not None}

    shops: dict[uuid.UUID, str] = {}
    if ds_ids:
        for uid, sname in (
            await db.execute(
                select(DropshipperProfile.user_id, DropshipperProfile.shop_name).where(
                    DropshipperProfile.user_id.in_(ds_ids)
                )
            )
        ).all():
            shops[uid] = sname

    actors: dict[uuid.UUID, str] = {}
    if actor_ids:
        for u in (await db.scalars(select(User).where(User.id.in_(actor_ids)))).all():
            actors[u.id] = u.full_name or u.email or str(u.id)

    q_norm = (q or "").strip().lower()
    out: list[PartnerAccountEventRead] = []
    for r in rows:
        shop_val = shops.get(r.dropshipper_id)
        summary_text = (r.reason or "").strip()
        if not summary_text:
            meta = dict(r.event_metadata or {})
            amt_txt = f"৳{int(r.amount):,}" if r.amount is not None else ""
            raw_method = (r.method or "").strip()
            method_labels = {
                "bkash": "bKash",
                "nagad": "Nagad",
                "rocket": "Rocket",
                "bank": "Bank",
                "wallet": "Wallet",
                "admin_grant": "Admin Grant",
            }
            method_txt = method_labels.get(raw_method.lower(), raw_method)
            plan_txt = str(meta.get("plan_name") or meta.get("plan_slug") or "").strip()
            cycle_txt = str(meta.get("billing_cycle") or "").strip()
            et = r.event_type or ""
            if et in (
                "plan_purchased",
                "plan_activated",
                "plan_changed",
                "plan_renewed",
                "plan_auto_renewed",
            ):
                verb = (
                    "Upgraded to"
                    if et == "plan_changed"
                    else ("Renewed" if et in ("plan_renewed", "plan_auto_renewed") else "Purchased")
                )
                parts = [f"{verb} {plan_txt or 'plan'}".strip()]
                if cycle_txt:
                    parts[-1] = f"{parts[-1]} ({cycle_txt})"
                if amt_txt:
                    parts.append(amt_txt)
                if method_txt:
                    parts.append(f"via {method_txt}")
                summary_text = " · ".join(parts)
            elif et.startswith("topup_"):
                action = et.replace("topup_", "").replace("_", " ").title()
                parts = [f"Wallet Top-Up {action}"]
                if amt_txt:
                    parts.append(amt_txt)
                if method_txt:
                    parts.append(f"via {method_txt}")
                summary_text = " · ".join(parts)
            elif et.startswith("payout_"):
                action = et.replace("payout_", "").replace("_", " ").title()
                parts = [f"Payout {action}"]
                if amt_txt:
                    parts.append(amt_txt)
                if method_txt:
                    parts.append(f"via {method_txt}")
                summary_text = " · ".join(parts)
        if q_norm and (
            q_norm not in summary_text.lower()
            and q_norm not in (r.event_type or "").lower()
            and q_norm not in (shop_val or "").lower()
        ):
            continue
        out.append(
            PartnerAccountEventRead(
                id=r.id,
                dropshipper_id=r.dropshipper_id,
                shop_name=shop_val,
                event_type=r.event_type,
                actor_name=actors.get(r.actor_user_id) if r.actor_user_id else None,
                summary=summary_text,
                details=dict(r.event_metadata or {}),
                created_at=r.occurred_at,
            )
        )
    return out


async def list_events(
    db: AsyncSession,
    *,
    profile_id: uuid.UUID | None = None,
    event_type: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> AdminEventListResponse:
    ds_id: uuid.UUID | None = None
    if profile_id is not None:
        profile = await _get_profile_or_404(db, profile_id)
        ds_id = profile.user_id
    items = await _collect_events(
        db,
        dropshipper_id=ds_id,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        q=q,
    )
    total = len(items)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return AdminEventListResponse(
        items=items[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_events_xlsx(
    db: AsyncSession,
    *,
    event_type: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
) -> bytes:
    items = await _collect_events(
        db, event_type=event_type, date_from=date_from, date_to=date_to, q=q
    )
    headers = ("Timestamp (Dhaka)", "Shop", "Event Type", "Actor", "Summary")
    data = [
        (ev.created_at, ev.shop_name or "", ev.event_type, ev.actor_name or "System", ev.summary)
        for ev in items
    ]
    return _build_xlsx("Activity Log", headers, data)


async def list_partner_notes(
    db: AsyncSession, profile_id: uuid.UUID
) -> PartnerAdminNoteListResponse:
    from app.models.dropshipper_subscription import AccountEventType, DropshipperAccountEvent

    profile = await _get_profile_or_404(db, profile_id)
    notes = list(
        (
            await db.scalars(
                select(DropshipperAdminNote)
                .where(DropshipperAdminNote.profile_id == profile_id)
                .order_by(desc(DropshipperAdminNote.created_at))
            )
        ).all()
    )
    rej_events = list(
        (
            await db.scalars(
                select(DropshipperAccountEvent)
                .where(
                    DropshipperAccountEvent.dropshipper_id == profile.user_id,
                    DropshipperAccountEvent.event_type
                    == AccountEventType.APPLICATION_REJECTED.value,
                    DropshipperAccountEvent.reason.is_not(None),
                )
                .order_by(desc(DropshipperAccountEvent.occurred_at))
            )
        ).all()
    )

    author_ids: set[uuid.UUID] = {n.author_id for n in notes if n.author_id is not None}
    for ev in rej_events:
        if ev.actor_user_id is not None:
            author_ids.add(ev.actor_user_id)
    authors: dict[uuid.UUID, str] = {}
    if author_ids:
        for u in (await db.scalars(select(User).where(User.id.in_(author_ids)))).all():
            authors[u.id] = u.full_name or u.email or str(u.id)

    items: list[PartnerAdminNoteRead] = [
        PartnerAdminNoteRead(
            id=n.id,
            profile_id=n.profile_id,
            dropshipper_id=n.dropshipper_id,
            author_id=n.author_id,
            author_name=authors.get(n.author_id) if n.author_id else None,
            body=n.body,
            created_at=n.created_at,
        )
        for n in notes
    ]
    existing_bodies = {n.body.strip() for n in notes}
    for ev in rej_events:
        reason_text = (ev.reason or "").strip()
        if not reason_text:
            continue
        formatted = f"[Rejection reason] {reason_text}"
        if formatted in existing_bodies:
            continue
        existing_bodies.add(formatted)
        items.append(
            PartnerAdminNoteRead(
                id=ev.id,
                profile_id=profile.id,
                dropshipper_id=profile.user_id,
                author_id=ev.actor_user_id,
                author_name=authors.get(ev.actor_user_id) if ev.actor_user_id else None,
                body=formatted,
                created_at=ev.occurred_at,
            )
        )
    items.sort(key=lambda item: item.created_at, reverse=True)
    return PartnerAdminNoteListResponse(items=items, total=len(items))


async def create_partner_note(
    db: AsyncSession,
    profile_id: uuid.UUID,
    body: str,
    *,
    actor: User,
) -> PartnerAdminNoteRead:
    profile = await _get_profile_or_404(db, profile_id)
    cleaned = body.strip()
    if len(cleaned) < 2:
        raise UnprocessableError("Note body must be at least 2 characters.")
    note = DropshipperAdminNote(
        profile_id=profile.id,
        dropshipper_id=profile.user_id,
        author_id=actor.id,
        body=cleaned,
    )
    db.add(note)
    await db.flush()
    await record_account_event(
        db,
        dropshipper_id=profile.user_id,
        event_type="admin_note_added",
        actor_id=actor.id,
        summary=cleaned[:140],
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action="dropshipper.admin_note_created",
        target_type="dropshipper_profile",
        target_id=profile.id,
        metadata={"note_id": str(note.id)},
    )
    await db.commit()
    return PartnerAdminNoteRead(
        id=note.id,
        profile_id=note.profile_id,
        dropshipper_id=note.dropshipper_id,
        author_id=actor.id,
        author_name=actor.full_name or actor.email,
        body=note.body,
        created_at=note.created_at,
    )


# ---------------------------------------------------------------------------
# 4. Reports, Wallet Adjustments & Partner Export (.xlsx)
# ---------------------------------------------------------------------------


async def list_wallet_adjustments(
    db: AsyncSession,
    *,
    q: str | None = None,
    entry_type: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> AdminWalletAdjustmentListResponse:
    stmt = select(DropshipperWalletTransaction)
    normalized_type = (entry_type or "").strip().lower()
    if normalized_type == "all":
        pass
    elif normalized_type:
        stmt = stmt.where(DropshipperWalletTransaction.entry_type == normalized_type)
    else:
        stmt = stmt.where(
            DropshipperWalletTransaction.entry_type == WalletEntryType.ADMIN_ADJUSTMENT.value
        )

    txs = list(
        (await db.scalars(stmt.order_by(desc(DropshipperWalletTransaction.created_at)))).all()
    )
    ds_ids = {t.dropshipper_id for t in txs}
    prof_map: dict[uuid.UUID, tuple[uuid.UUID | None, str]] = {}
    if ds_ids:
        for pid, uid, sname in (
            await db.execute(
                select(
                    DropshipperProfile.id,
                    DropshipperProfile.user_id,
                    DropshipperProfile.shop_name,
                ).where(DropshipperProfile.user_id.in_(ds_ids))
            )
        ).all():
            prof_map[uid] = (pid, sname)

    q_norm = (q or "").strip().lower()
    rows: list[AdminWalletAdjustmentRow] = []
    for t in txs:
        pid_opt, sname_val = prof_map.get(t.dropshipper_id, (None, ""))
        if (
            q_norm
            and q_norm not in sname_val.lower()
            and q_norm not in (t.note or "").lower()
            and q_norm not in (t.entry_type or "").lower()
        ):
            continue
        rows.append(
            AdminWalletAdjustmentRow(
                id=t.id,
                dropshipper_id=t.dropshipper_id,
                profile_id=pid_opt,
                shop_name=sname_val,
                entry_type=t.entry_type,
                bucket=t.balance_bucket,
                amount=int(t.amount or 0),
                balance_after=int(t.running_balance) if t.running_balance is not None else None,
                note=t.note,
                created_at=t.created_at,
            )
        )
    total = len(rows)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return AdminWalletAdjustmentListResponse(
        items=rows[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_wallet_adjustments_xlsx(
    db: AsyncSession,
    *,
    q: str | None = None,
    entry_type: str | None = None,
) -> bytes:
    res = await list_wallet_adjustments(
        db, q=q, entry_type=entry_type, page=1, page_size=_MAX_EXPORT_ROWS
    )
    headers = (
        "Date (Dhaka)",
        "Shop",
        "Entry Type",
        "Bucket",
        "Amount (BDT)",
        "Balance After (BDT)",
        "Note",
    )
    data = [
        (r.created_at, r.shop_name, r.entry_type, r.bucket, r.amount, r.balance_after, r.note)
        for r in res.items
    ]
    return _build_xlsx("Wallet Ledger", headers, data)


async def _collect_partner_performance(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    sort_by: str = "orders_received",
    sort_dir: str = "desc",
) -> list[PartnerPerformanceRow]:
    profiles = list((await db.scalars(select(DropshipperProfile))).all())
    plans_by_id = {p.id: p.name for p in (await db.scalars(select(DropshipperPlan))).all()}
    subs_by_user = {
        s.dropshipper_id: plans_by_id.get(s.plan_id, "Starter")
        for s in (await db.scalars(select(DropshipperSubscription))).all()
    }

    order_stmt = select(Order).where(Order.dropshipper_id.is_not(None))
    if date_from is not None:
        start_utc = datetime(
            date_from.year, date_from.month, date_from.day, tzinfo=DHAKA_TZ
        ).astimezone(UTC)
        order_stmt = order_stmt.where(Order.created_at >= start_utc)
    if date_to is not None:
        end_utc = (
            datetime(date_to.year, date_to.month, date_to.day, tzinfo=DHAKA_TZ) + timedelta(days=1)
        ).astimezone(UTC)
        order_stmt = order_stmt.where(Order.created_at < end_utc)

    orders_by_user: dict[uuid.UUID, list[Order]] = defaultdict(list)
    for o in (await db.scalars(order_stmt)).all():
        if o.dropshipper_id is not None:
            orders_by_user[o.dropshipper_id].append(o)

    q_norm = (q or "").strip().lower()
    rows: list[PartnerPerformanceRow] = []
    for p in profiles:
        if q_norm and q_norm not in p.shop_name.lower() and q_norm not in p.shop_phone.lower():
            continue
        ords = orders_by_user.get(p.user_id, [])
        rec = len(ords)
        deliv = sum(1 for o in ords if o.status == OrderStatus.DELIVERED.value)
        canc = sum(1 for o in ords if o.status == OrderStatus.CANCELLED.value)
        ret = sum(1 for o in ords if o.status == OrderStatus.RETURNED.value)
        rev = sum(int(o.total or 0) for o in ords if o.status == OrderStatus.DELIVERED.value)
        rows.append(
            PartnerPerformanceRow(
                profile_id=p.id,
                dropshipper_id=p.user_id,
                shop_name=p.shop_name,
                shop_phone=p.shop_phone,
                status=p.status,
                tier=p.tier,
                plan_name=subs_by_user.get(p.user_id, "Starter"),
                orders_received=rec,
                orders_delivered=deliv,
                orders_cancelled=canc,
                orders_returned=ret,
                delivery_rate=_rate(deliv, rec),
                cancel_rate=_rate(canc, rec),
                rto_rate=_rate(ret, rec),
                gross_revenue=rev,
                available_balance=int(p.available_balance or 0),
            )
        )

    reverse = sort_dir.lower() != "asc"
    valid_attrs = {
        "orders_received",
        "orders_delivered",
        "orders_cancelled",
        "orders_returned",
        "rto_rate",
        "cancel_rate",
        "gross_revenue",
        "available_balance",
        "shop_name",
    }
    attr = sort_by if sort_by in valid_attrs else "orders_received"
    rows.sort(
        key=lambda r: (
            getattr(r, attr).lower() if isinstance(getattr(r, attr), str) else getattr(r, attr)
        ),
        reverse=reverse,
    )
    return rows


async def list_partner_performance(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    sort_by: str = "orders_received",
    sort_dir: str = "desc",
    page: int = 1,
    page_size: int = 25,
) -> PartnerPerformanceListResponse:
    rows = await _collect_partner_performance(
        db, date_from=date_from, date_to=date_to, q=q, sort_by=sort_by, sort_dir=sort_dir
    )
    total = len(rows)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return PartnerPerformanceListResponse(
        items=rows[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_partner_performance_xlsx(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    sort_by: str = "orders_received",
    sort_dir: str = "desc",
) -> bytes:
    rows = await _collect_partner_performance(
        db, date_from=date_from, date_to=date_to, q=q, sort_by=sort_by, sort_dir=sort_dir
    )
    headers = (
        "Shop Name",
        "Phone",
        "Status",
        "Tier",
        "Plan",
        "Received",
        "Delivered",
        "Cancelled",
        "Returned (RTO)",
        "Delivery %",
        "Cancel %",
        "RTO %",
        "Revenue (BDT)",
        "Available Wallet (BDT)",
    )
    data = [
        (
            r.shop_name,
            r.shop_phone,
            r.status,
            r.tier,
            r.plan_name,
            r.orders_received,
            r.orders_delivered,
            r.orders_cancelled,
            r.orders_returned,
            r.delivery_rate,
            r.cancel_rate,
            r.rto_rate,
            r.gross_revenue,
            r.available_balance,
        )
        for r in rows
    ]
    return _build_xlsx("Partner Performance", headers, data)


async def _collect_inventory_demand(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
) -> list[InventoryDemandRow]:
    stmt = (
        select(
            Product.id,
            Product.slug,
            Product.title,
            Product.dropship_price,
            Product.quantity,
            func.count(func.distinct(Order.id)).label("orders_count"),
            func.coalesce(func.sum(OrderItem.quantity), 0).label("units_ordered"),
            func.coalesce(func.sum(OrderItem.line_total), 0).label("gross_sales"),
        )
        .join(OrderItem, OrderItem.product_id == Product.id)
        .join(Order, Order.id == OrderItem.order_id)
        .where(
            Order.dropshipper_id.is_not(None),
            Order.status != OrderStatus.CANCELLED.value,
        )
        .group_by(Product.id)
        .order_by(desc("units_ordered"))
    )
    if date_from is not None:
        start_utc = datetime(
            date_from.year, date_from.month, date_from.day, tzinfo=DHAKA_TZ
        ).astimezone(UTC)
        stmt = stmt.where(Order.created_at >= start_utc)
    if date_to is not None:
        end_utc = (
            datetime(date_to.year, date_to.month, date_to.day, tzinfo=DHAKA_TZ) + timedelta(days=1)
        ).astimezone(UTC)
        stmt = stmt.where(Order.created_at < end_utc)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Product.title.ilike(like), Product.slug.ilike(like)))

    rows = (await db.execute(stmt)).all()
    return [
        InventoryDemandRow(
            product_id=r[0],
            slug=r[1],
            title=r[2],
            dropship_price=r[3],
            stock_quantity=r[4],
            orders_count=int(r[5] or 0),
            units_ordered=int(r[6] or 0),
            gross_sales=int(r[7] or 0),
        )
        for r in rows
    ]


async def list_inventory_demand(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> InventoryDemandListResponse:
    rows = await _collect_inventory_demand(db, date_from=date_from, date_to=date_to, q=q)
    total = len(rows)
    pages = max(1, math.ceil(total / page_size)) if total else 1
    start = (page - 1) * page_size
    return InventoryDemandListResponse(
        items=rows[start : start + page_size],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


async def export_inventory_demand_xlsx(
    db: AsyncSession,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
) -> bytes:
    rows = await _collect_inventory_demand(db, date_from=date_from, date_to=date_to, q=q)
    headers = (
        "Slug",
        "Product Title",
        "Dropship Price (BDT)",
        "Stock Remaining",
        "Dropship Orders",
        "Units Ordered",
        "Gross Sales (BDT)",
    )
    data = [
        (
            r.slug,
            r.title,
            r.dropship_price if r.dropship_price is not None else "",
            r.stock_quantity if r.stock_quantity is not None else "",
            r.orders_count,
            r.units_ordered,
            r.gross_sales,
        )
        for r in rows
    ]
    return _build_xlsx("Inventory Demand", headers, data)


async def export_partners_xlsx(
    db: AsyncSession,
    *,
    status: str | None = None,
    q: str | None = None,
) -> bytes:
    stmt = select(DropshipperProfile).order_by(desc(DropshipperProfile.created_at))
    if status and status != "all":
        stmt = stmt.where(DropshipperProfile.status == status)
    profiles = list((await db.scalars(stmt)).all())
    q_norm = (q or "").strip().lower()
    if q_norm:
        profiles = [
            p
            for p in profiles
            if q_norm in p.shop_name.lower()
            or q_norm in p.shop_phone.lower()
            or q_norm in p.shop_slug.lower()
        ]
    headers = (
        "Shop Name",
        "Slug",
        "Phone",
        "Status",
        "Tier",
        "Pending Wallet (BDT)",
        "Available Wallet (BDT)",
        "Total Earned (BDT)",
        "Delivered",
        "Returned",
        "Auto-Forward",
        "Created (Dhaka)",
    )
    data = [
        (
            p.shop_name,
            p.shop_slug,
            p.shop_phone,
            p.status,
            p.tier,
            p.pending_balance,
            p.available_balance,
            p.total_earned,
            p.delivered_count,
            p.returned_count,
            "Locked OFF" if p.auto_forward_locked else ("ON" if p.auto_forward_orders else "OFF"),
            p.created_at,
        )
        for p in profiles
    ]
    return _build_xlsx("Dropshipper Partners", headers, data)
