"""Batched, read-only admin order ops enrichment (partner, wallet, F1 courier risk, closure reason).

All queries in this module are strictly read-only and batched across a page of orders so
GET /api/v1/admin/orders and GET /api/v1/admin/orders/{id} never introduce N+1 queries or
accidental write-on-GET commits.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.courier import CourierShipment
from app.models.courier_check import CourierCheckResult
from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    WalletEntryType,
)
from app.models.order import ActivityAction, CallStatus, Order, OrderActivity, OrderStatus
from app.models.return_request import CustomerReturnRequest
from app.models.user import User
from app.schemas.order import (
    OrderClosureReason,
    OrderCourierProviderStat,
    OrderCourierRiskSummary,
    OrderPartnerSummary,
    OrderWalletSettlement,
)
from app.services.courier import service as courier_check_service
from app.services.order_risk_service import normalize_bd_phone_candidates

_PROVIDER_DISPLAY: dict[str, str] = {
    "steadfast": "Steadfast",
    "pathao": "Pathao",
    "redx": "RedX",
    "paperfly": "Paperfly",
    "ecourier": "eCourier",
}

_CLOSED_STATUSES = (OrderStatus.CANCELLED.value, OrderStatus.RETURNED.value)


@dataclass(frozen=True)
class OrderOpsEnrichment:
    partner_summary: OrderPartnerSummary | None = None
    wallet_settlement: OrderWalletSettlement | None = None
    courier_risk_summary: OrderCourierRiskSummary | None = None
    closure_reason: OrderClosureReason | None = None


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _pct(rate: float | None) -> float | None:
    if rate is None:
        return None
    return round(rate * 100.0, 1)


def _clean_text(value: object, *, limit: int = 300) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text[:limit] if text else None


async def _load_partner_summaries(
    db: AsyncSession,
    dropshipper_ids: set[uuid.UUID],
) -> dict[uuid.UUID, OrderPartnerSummary]:
    if not dropshipper_ids:
        return {}

    profile_rows = (
        await db.execute(
            select(DropshipperProfile, User.full_name, User.phone)
            .outerjoin(User, User.id == DropshipperProfile.user_id)
            .where(DropshipperProfile.user_id.in_(dropshipper_ids))
        )
    ).all()

    sub_rows = (
        await db.execute(
            select(
                DropshipperSubscription.dropshipper_id,
                DropshipperSubscription.status,
                DropshipperPlan.name,
                DropshipperPlan.slug,
            )
            .join(DropshipperPlan, DropshipperPlan.id == DropshipperSubscription.plan_id)
            .where(DropshipperSubscription.dropshipper_id.in_(dropshipper_ids))
        )
    ).all()

    plan_by_user: dict[uuid.UUID, tuple[str, str]] = {}
    for uid, sub_status, plan_name, plan_slug in sub_rows:
        if sub_status in (SubscriptionStatus.ACTIVE.value, SubscriptionStatus.GRACE.value):
            plan_by_user[uid] = (str(plan_name), str(plan_slug))

    summaries: dict[uuid.UUID, OrderPartnerSummary] = {}
    for profile, user_full_name, user_phone in profile_rows:
        plan_name, plan_slug = plan_by_user.get(profile.user_id, ("Starter", "starter"))
        kyc_verified = profile.status == DropshipperStatus.APPROVED.value and bool(
            (profile.nid_number or "").strip() or profile.nid_front_key or profile.nid_front_url
        )
        summaries[profile.user_id] = OrderPartnerSummary(
            profile_id=profile.id,
            user_id=profile.user_id,
            partner_name=(user_full_name or "").strip() or profile.shop_name,
            shop_name=profile.shop_name,
            shop_slug=profile.shop_slug,
            partner_phone=(profile.shop_phone or "").strip() or (user_phone or "").strip(),
            partner_plan=plan_name,
            partner_plan_slug=plan_slug,
            partner_status=profile.status,
            kyc_verified=kyc_verified,
            profile_url=f"/admin/dropshipping/partners/{profile.id}",
        )
    return summaries


async def _load_wallet_settlements(
    db: AsyncSession,
    dropship_orders: list[Order],
    *,
    held_ids: set[uuid.UUID],
) -> dict[uuid.UUID, OrderWalletSettlement]:
    if not dropship_orders:
        return {}

    order_ids = [o.id for o in dropship_orders]
    tx_rows = (
        (
            await db.execute(
                select(DropshipperWalletTransaction)
                .where(DropshipperWalletTransaction.order_id.in_(order_ids))
                .order_by(
                    DropshipperWalletTransaction.created_at.desc(),
                    DropshipperWalletTransaction.id.desc(),
                )
            )
        )
        .scalars()
        .all()
    )

    tx_by_order: dict[uuid.UUID, list[DropshipperWalletTransaction]] = {}
    for tx in tx_rows:
        if tx.order_id is not None:
            tx_by_order.setdefault(tx.order_id, []).append(tx)

    review_reasons: dict[uuid.UUID, str] = {}
    if held_ids:
        hold_rows = (
            await db.execute(
                select(OrderActivity.order_id, OrderActivity.summary, OrderActivity.detail)
                .where(
                    OrderActivity.order_id.in_(held_ids),
                    OrderActivity.action == ActivityAction.NOTE_CHANGED.value,
                )
                .order_by(OrderActivity.created_at.desc(), OrderActivity.id.desc())
            )
        ).all()
        for oid, summary, detail in hold_rows:
            if oid in review_reasons or not isinstance(detail, dict):
                continue
            if detail.get("needs_admin_review") is True:
                reason = _clean_text(detail.get("reason")) or _clean_text(summary)
                if reason:
                    review_reasons[oid] = reason

    result: dict[uuid.UUID, OrderWalletSettlement] = {}
    for order in dropship_orders:
        txs = tx_by_order.get(order.id, [])
        status: Literal["unsettled", "pending", "credited", "clawed_back"] = "unsettled"
        primary_tx: DropshipperWalletTransaction | None = None
        unlock_at: datetime | None = None
        unlocked_at: datetime | None = None

        clawback_tx = next(
            (
                t
                for t in txs
                if t.entry_type
                in (WalletEntryType.PROFIT_CLAWBACK.value, WalletEntryType.DEBIT_RTO.value)
            ),
            None,
        )
        unlock_tx = next(
            (t for t in txs if t.entry_type == WalletEntryType.UNLOCK_AVAILABLE.value),
            None,
        )
        pending_tx = next(
            (t for t in txs if t.entry_type == WalletEntryType.CREDIT_PENDING.value),
            None,
        )

        if clawback_tx is not None:
            status = "clawed_back"
            primary_tx = clawback_tx
        elif unlock_tx is not None:
            status = "credited"
            primary_tx = unlock_tx
            unlocked_at = _utc(unlock_tx.created_at)
        elif pending_tx is not None:
            unlock_at = _utc(pending_tx.unlock_at)
            unlocked_at = _utc(pending_tx.unlocked_at)
            status = "credited" if unlocked_at is not None else "pending"
            primary_tx = pending_tx

        needs_review = order.id in held_ids
        result[order.id] = OrderWalletSettlement(
            status=status,
            pricing_review_required=needs_review,
            pricing_review_reason=review_reasons.get(order.id) if needs_review else None,
            ledger_entry_id=primary_tx.id if primary_tx is not None else None,
            amount=primary_tx.amount if primary_tx is not None else order.dropship_profit_amount,
            unlock_at=unlock_at,
            unlocked_at=unlocked_at,
            note=_clean_text(primary_tx.note) if primary_tx is not None else None,
        )
    return result


async def _load_courier_risk_summaries(
    db: AsyncSession,
    orders: list[Order],
) -> dict[uuid.UUID, OrderCourierRiskSummary]:
    if not orders:
        return {}

    phone_by_order: dict[uuid.UUID, str] = {}
    canonical_phones: set[str] = set()
    for order in orders:
        canonical, _variants = normalize_bd_phone_candidates(order.phone)
        if canonical:
            phone_by_order[order.id] = canonical
            canonical_phones.add(canonical)

    if not canonical_phones:
        return {}

    rows = (
        (
            await db.execute(
                select(CourierCheckResult).where(CourierCheckResult.phone.in_(canonical_phones))
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return {}

    by_phone: dict[str, list[CourierCheckResult]] = {}
    for row in rows:
        by_phone.setdefault(row.phone, []).append(row)

    cache_limit = timedelta(hours=max(1, int(settings.courier_check_cache_hours)))
    now = datetime.now(UTC)

    summary_by_phone: dict[str, OrderCourierRiskSummary] = {}
    for phone, phone_rows in by_phone.items():
        parsed = []
        checked_times: list[datetime] = []
        for row in phone_rows:
            item = courier_check_service._from_row(row.provider, row.payload)
            parsed.append(item)
            ts = _utc(row.checked_at)
            if ts is not None:
                checked_times.append(ts)

        totals = courier_check_service._totals(parsed)
        provider_stats: list[OrderCourierProviderStat] = []
        for item in parsed:
            if item.status not in {"ok", "unverified"}:
                continue
            if item.delivered is not None and item.returned_or_cancelled is not None:
                total_p = (
                    item.total_parcels
                    if item.total_parcels is not None
                    else item.delivered + item.returned_or_cancelled
                )
                provider_stats.append(
                    OrderCourierProviderStat(
                        name=_PROVIDER_DISPLAY.get(item.provider.lower(), item.provider.title()),
                        total=total_p,
                        delivered=item.delivered,
                        cancelled=item.returned_or_cancelled,
                        success_rate=_pct(item.success_rate),
                    )
                )
            elif item.success_rate is not None:
                provider_stats.append(
                    OrderCourierProviderStat(
                        name=_PROVIDER_DISPLAY.get(item.provider.lower(), item.provider.title()),
                        total=0,
                        delivered=0,
                        cancelled=0,
                        success_rate=_pct(item.success_rate),
                    )
                )
        provider_stats.sort(key=lambda s: s.total, reverse=True)

        checked_at = max(checked_times) if checked_times else None
        stale = checked_at is None or (now - checked_at) > cache_limit
        if totals.total_parcels == 0 and totals.success_rate is None and not provider_stats:
            continue

        summary_by_phone[phone] = OrderCourierRiskSummary(
            risk_level=courier_check_service.risk_level(totals.success_rate),
            overall_success_rate=_pct(totals.success_rate),
            total_parcels=int(totals.total_parcels or 0),
            delivered_parcels=int(totals.delivered or 0),
            cancelled_parcels=int(totals.returned_or_cancelled or 0),
            checked_at=checked_at,
            stale=stale,
            providers=provider_stats,
        )

    out: dict[uuid.UUID, OrderCourierRiskSummary] = {}
    for oid, phone in phone_by_order.items():
        summary = summary_by_phone.get(phone)
        if summary is not None:
            out[oid] = summary
    return out


async def _load_closure_reasons(
    db: AsyncSession,
    orders: list[Order],
) -> dict[uuid.UUID, OrderClosureReason]:
    closed = [o for o in orders if o.status in _CLOSED_STATUSES]
    if not closed:
        return {}

    closed_ids = [o.id for o in closed]

    activity_rows = (
        await db.execute(
            select(OrderActivity, User.full_name)
            .outerjoin(User, User.id == OrderActivity.actor_user_id)
            .where(
                OrderActivity.order_id.in_(closed_ids),
                OrderActivity.action.in_(
                    (
                        ActivityAction.RETURN_REQUESTED.value,
                        ActivityAction.STATUS_CHANGED.value,
                        ActivityAction.COURIER_WEBHOOK.value,
                        ActivityAction.NOTE_CHANGED.value,
                    )
                ),
            )
            .order_by(OrderActivity.created_at.desc(), OrderActivity.id.desc())
        )
    ).all()

    activities_by_order: dict[uuid.UUID, list[tuple[OrderActivity, str | None]]] = {}
    for act, actor_name in activity_rows:
        activities_by_order.setdefault(act.order_id, []).append((act, actor_name))

    return_reqs = (
        (
            await db.execute(
                select(CustomerReturnRequest)
                .where(CustomerReturnRequest.order_id.in_(closed_ids))
                .order_by(CustomerReturnRequest.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    ret_req_by_order: dict[uuid.UUID, CustomerReturnRequest] = {}
    for req in return_reqs:
        ret_req_by_order.setdefault(req.order_id, req)

    shipments = (
        (
            await db.execute(
                select(CourierShipment)
                .where(CourierShipment.order_id.in_(closed_ids))
                .order_by(CourierShipment.updated_at.desc())
            )
        )
        .scalars()
        .all()
    )
    shipment_by_order: dict[uuid.UUID, CourierShipment] = {}
    for ship in shipments:
        if ship.order_id is not None:
            shipment_by_order.setdefault(ship.order_id, ship)

    result: dict[uuid.UUID, OrderClosureReason] = {}
    for order in closed:
        closure_type: Literal["cancelled", "returned"] = (
            "returned" if order.status == OrderStatus.RETURNED.value else "cancelled"
        )
        found: OrderClosureReason | None = None

        # 1. Explicit reason logged in order activity (staff status reason, return request, webhook)
        for act, act_actor in activities_by_order.get(order.id, []):
            detail = act.detail if isinstance(act.detail, dict) else {}
            reason_text = (
                _clean_text(detail.get("reason"))
                or _clean_text(detail.get("return_reason"))
                or _clean_text(detail.get("cancel_reason"))
                or _clean_text(detail.get("tracking_message"))
            )
            if reason_text:
                code = _clean_text(detail.get("reason_code"), limit=64) or act.action
                found = OrderClosureReason(
                    type=closure_type,
                    code=code,
                    label=reason_text,
                    reported_by=act_actor or ("Courier" if "courier" in act.action else "Staff"),
                    reported_at=_utc(act.created_at),
                )
                break

        # 2. Customer self-service return request
        if found is None and order.id in ret_req_by_order:
            req = ret_req_by_order[order.id]
            label = _clean_text(req.reason)
            if label:
                found = OrderClosureReason(
                    type=closure_type,
                    code=f"customer_{req.request_type}",
                    label=label,
                    reported_by="Customer return request",
                    reported_at=_utc(req.created_at),
                )

        # 3. Call status marked as fake
        if found is None and order.call_status == CallStatus.FAKE.value:
            found = OrderClosureReason(
                type=closure_type,
                code="fake_order",
                label="Marked as fake order during call verification",
                reported_by="Call verification",
                reported_at=_utc(order.updated_at),
            )

        # 4. Steadfast courier shipment return/cancel status
        if found is None and order.id in shipment_by_order:
            ship = shipment_by_order[order.id]
            raw_status = (ship.return_status or ship.delivery_status or "").strip()
            if raw_status and raw_status.lower() not in {"in_review", "pending"}:
                pretty = raw_status.replace("_", " ").capitalize()
                found = OrderClosureReason(
                    type=closure_type,
                    code=raw_status.lower()[:64],
                    label=f"{ship.provider.title()} courier status: {pretty}",
                    reported_by=f"{ship.provider.title()} Courier",
                    reported_at=_utc(ship.last_synced_at or ship.updated_at),
                )

        if found is not None:
            result[order.id] = found

    return result


async def enrich_admin_orders(
    db: AsyncSession,
    orders: list[Order],
    *,
    held_ids: set[uuid.UUID] | None = None,
) -> dict[uuid.UUID, OrderOpsEnrichment]:
    """Batch-load partner, wallet, F1 courier risk, and closure reason for admin orders."""
    if not orders:
        return {}

    ds_orders = [o for o in orders if o.dropshipper_id is not None]
    ds_ids = {o.dropshipper_id for o in ds_orders if o.dropshipper_id is not None}

    resolved_held: set[uuid.UUID]
    if held_ids is not None:
        resolved_held = held_ids
    elif ds_orders:
        from app.services import dropship_routing_service

        resolved_held = await dropship_routing_service.get_orders_held_for_admin_review(
            db, [o.id for o in ds_orders]
        )
    else:
        resolved_held = set()

    partners = await _load_partner_summaries(db, ds_ids)
    wallets = await _load_wallet_settlements(db, ds_orders, held_ids=resolved_held)
    risks = await _load_courier_risk_summaries(db, orders)
    closures = await _load_closure_reasons(db, orders)

    return {
        order.id: OrderOpsEnrichment(
            partner_summary=(
                partners.get(order.dropshipper_id) if order.dropshipper_id is not None else None
            ),
            wallet_settlement=wallets.get(order.id),
            courier_risk_summary=risks.get(order.id),
            closure_reason=closures.get(order.id),
        )
        for order in orders
    }
