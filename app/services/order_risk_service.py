"""Unified customer phone fake-order & return-risk assessment service (Phase 1 / F1).

Combines:
1. Cross-store + retail own-DB aggregates by normalized BD phone (lifetime, 90d, 24h velocity).
   NEVER exposes another store's name, partner, customer name, address, or order items.
2. Courier success-ratio signals via the existing pluggable courier adapter stack
   (`app.services.courier.service`), with fail-open degradation and circuit-breaking.
3. Admin-configurable thresholds on `dropshipping_settings` (audited via settings API).
4. Optional high-risk advance delivery charge gate (default OFF) with audited admin override.

Privacy: raw phone numbers are NEVER written to logs or audit metadata (masked as `017****2233`).
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, UnprocessableError
from app.core.logging import get_logger
from app.models.dropshipping import DropshippingSettings
from app.models.order import Order, OrderStatus
from app.models.user import User
from app.schemas.common import WriteModel
from app.schemas.customer_report import CourierCheck, RiskLevel
from app.schemas.inquiry import normalize_phone
from app.services import audit_service, dropshipping_service
from app.services.courier.service import read_courier_check, refresh_courier_check
from app.services.redis_client import redis_client

logger = get_logger("order_risk")

_OWN_DB_CACHE_TTL_SECONDS = 60
_CB_FAILURE_THRESHOLD = 3
_CB_OPEN_SECONDS = 120.0
_cb_state: dict[str, tuple[int, float]] = {}  # key -> (consecutive_failures, open_until_monotonic)


class OwnDbRiskSummary(BaseModel):
    """Aggregate-only own-DB delivery history across ALL stores and retail. Zero PII."""

    total_orders: int = 0
    delivered: int = 0
    returned: int = 0
    cancelled: int = 0
    success_ratio: float | None = None
    total_orders_90d: int = 0
    delivered_90d: int = 0
    returned_90d: int = 0
    cancelled_90d: int = 0
    success_ratio_90d: float | None = None
    orders_last_24h: int = 0


class PartnerOrderRiskRead(BaseModel):
    """Privacy-safe risk summary for partners: badge, reasons, own-DB counts (no raw courier)."""

    risk_level: RiskLevel
    is_new_customer: bool
    call_first: bool
    advance_required: bool
    reasons_bn: list[str] = Field(default_factory=list)
    reasons_en: list[str] = Field(default_factory=list)
    own_db: OwnDbRiskSummary
    courier_success_rate: float | None = None
    courier_finished_parcels: int = 0
    courier_checked_at: datetime | None = None


class AdminOrderRiskRead(PartnerOrderRiskRead):
    """Full staff risk assessment including courier provider breakdown."""

    courier_check: CourierCheck | None = None


class RiskAdvanceOverrideRequest(WriteModel):
    reason: str = Field(min_length=3, max_length=500)


class RiskAdvanceOverrideResponse(BaseModel):
    order_id: uuid.UUID
    order_number: str
    risk_advance_override_reason: str
    risk_advance_override_by: uuid.UUID
    risk_advance_override_at: datetime


def mask_phone(phone: str | None) -> str:
    """Mask a phone number for logs and audit records so raw customer phones never leak."""
    raw = (phone or "").strip()
    if len(raw) <= 4:
        return "****"
    return f"{raw[:3]}****{raw[-4:]}"


def normalize_bd_phone_candidates(phone_raw: str | None) -> tuple[str, list[str]]:
    """Normalize a BD phone and return `(canonical_11_digit, query_variants)`."""
    raw = (phone_raw or "").strip()
    if not raw:
        return "", []
    try:
        canonical = normalize_phone(raw) or ""
    except ValueError:
        canonical = ""
    if not canonical:
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) == 13 and digits.startswith("8801"):
            canonical = digits[2:]
        elif len(digits) == 10 and digits.startswith("1"):
            canonical = f"0{digits}"
        elif len(digits) == 11 and digits.startswith("01"):
            canonical = digits
        else:
            return "", []
    variants: list[str] = list(
        {
            canonical,
            f"88{canonical}",
            f"+88{canonical}",
        }
    )
    return canonical, variants


def _ratio(delivered: int, rto_or_cancelled: int) -> float | None:
    finished = delivered + rto_or_cancelled
    if finished <= 0:
        return None
    return round(delivered / finished, 4)


def _cb_is_open(key: str) -> bool:
    failures, open_until = _cb_state.get(key, (0, 0.0))
    if failures >= _CB_FAILURE_THRESHOLD and time.monotonic() < open_until:
        return True
    if open_until and time.monotonic() >= open_until:
        _cb_state.pop(key, None)
    return False


def _cb_record_failure(key: str) -> None:
    failures, _ = _cb_state.get(key, (0, 0.0))
    failures += 1
    open_until = time.monotonic() + _CB_OPEN_SECONDS if failures >= _CB_FAILURE_THRESHOLD else 0.0
    _cb_state[key] = (failures, open_until)


def _cb_record_success(key: str) -> None:
    _cb_state.pop(key, None)


def reset_circuit_breaker() -> None:
    """Reset in-process circuit breaker state (used in tests)."""
    _cb_state.clear()


async def compute_own_db_summary(db: AsyncSession, phone_raw: str | None) -> OwnDbRiskSummary:
    """Compute aggregate-only delivery history across ALL stores and retail for a phone."""
    canonical, variants = normalize_bd_phone_candidates(phone_raw)
    if not canonical or not variants:
        return OwnDbRiskSummary()

    cache_key = f"risk:owndb:{canonical}"
    cached = await redis_client.get_str(cache_key)
    if cached:
        try:
            return OwnDbRiskSummary.model_validate(json.loads(cached))
        except Exception:  # noqa: BLE001
            pass

    now = datetime.now(UTC)
    cutoff_90d = now - timedelta(days=90)
    cutoff_24h = now - timedelta(hours=24)

    phone_cond = or_(*(Order.phone == v for v in variants))
    rows = (await db.execute(select(Order.status, Order.created_at).where(phone_cond))).all()

    total = 0
    delivered = 0
    returned = 0
    cancelled = 0
    total_90d = 0
    delivered_90d = 0
    returned_90d = 0
    cancelled_90d = 0
    last_24h = 0

    for status_val, created_at in rows:
        total += 1
        ts = (
            created_at.replace(tzinfo=UTC)
            if created_at and created_at.tzinfo is None
            else created_at
        )
        in_90d = ts is not None and ts >= cutoff_90d
        in_24h = ts is not None and ts >= cutoff_24h
        if in_90d:
            total_90d += 1
        if in_24h:
            last_24h += 1

        if status_val == OrderStatus.DELIVERED.value:
            delivered += 1
            if in_90d:
                delivered_90d += 1
        elif status_val == OrderStatus.RETURNED.value:
            returned += 1
            if in_90d:
                returned_90d += 1
        elif status_val == OrderStatus.CANCELLED.value:
            cancelled += 1
            if in_90d:
                cancelled_90d += 1

    summary = OwnDbRiskSummary(
        total_orders=total,
        delivered=delivered,
        returned=returned,
        cancelled=cancelled,
        success_ratio=_ratio(delivered, returned + cancelled),
        total_orders_90d=total_90d,
        delivered_90d=delivered_90d,
        returned_90d=returned_90d,
        cancelled_90d=cancelled_90d,
        success_ratio_90d=_ratio(delivered_90d, returned_90d + cancelled_90d),
        orders_last_24h=last_24h,
    )
    await redis_client.set_str(
        cache_key, summary.model_dump_json(), ttl_seconds=_OWN_DB_CACHE_TTL_SECONDS
    )
    return summary


def score_risk(
    *,
    own_db: OwnDbRiskSummary,
    courier: CourierCheck | None,
    ds_settings: DropshippingSettings,
    has_phone: bool,
) -> tuple[RiskLevel, bool, list[str], list[str]]:
    """Combine own-DB & courier signals into (level, is_new, reasons_bn, reasons_en)."""
    if not has_phone:
        return (
            "unknown",
            True,
            ["ফোন নম্বর নেই — ঝুঁকি নির্ধারণ করা যায়নি"],
            ["No phone number — risk cannot be assessed"],
        )

    min_finished = max(1, int(ds_settings.risk_min_finished_parcels or 3))
    high_below = (
        int(
            ds_settings.risk_high_success_below_pct
            if ds_settings.risk_high_success_below_pct is not None
            else 50
        )
        / 100.0
    )
    med_below = (
        int(
            ds_settings.risk_medium_success_below_pct
            if ds_settings.risk_medium_success_below_pct is not None
            else 80
        )
        / 100.0
    )
    rto_high = max(1, int(ds_settings.risk_own_db_rto_high_count or 2))
    rto_med = max(1, int(ds_settings.risk_own_db_rto_medium_count or 1))
    vel_limit = max(1, int(ds_settings.risk_velocity_24h_limit or 3))

    courier_finished = 0
    courier_rate: float | None = None
    if courier is not None and courier.totals is not None:
        courier_finished = int(courier.totals.delivered or 0) + int(
            courier.totals.returned_or_cancelled or 0
        )
        courier_rate = courier.totals.success_rate

    own_finished = own_db.delivered + own_db.returned + own_db.cancelled
    own_rto = own_db.returned + own_db.cancelled

    # First-time customer with no history anywhere -> unknown / new customer (NOT risky!)
    if own_db.total_orders == 0 and courier_finished == 0:
        return (
            "unknown",
            True,
            ["নতুন গ্রাহক — পূর্বের কোনো ডেলিভারি তথ্য নেই"],
            ["New customer — no prior delivery history"],
        )

    reasons_bn: list[str] = []
    reasons_en: list[str] = []
    severity = 0  # 0=unknown/low, 1=medium, 2=high

    # 1. Own-DB RTO/cancelled counts
    if own_rto >= rto_high:
        severity = max(severity, 2)
        reasons_bn.append(
            f"আমাদের সিস্টেমে আগে {own_db.returned}টি রিটার্ন ও {own_db.cancelled}টি বাতিল অর্ডার আছে"
        )
        reasons_en.append(
            f"{own_db.returned} returned and {own_db.cancelled} cancelled orders in our history"
        )
    elif own_rto >= rto_med:
        severity = max(severity, 1)
        reasons_bn.append(f"আমাদের সিস্টেমে আগে {own_rto}টি রিটার্ন/বাতিল অর্ডার আছে")
        reasons_en.append(f"{own_rto} prior returned/cancelled order(s) in our history")

    # 2. Own-DB success ratio (only when >= min_finished parcels)
    if own_finished >= min_finished and own_db.success_ratio is not None:
        pct = round(own_db.success_ratio * 100)
        if own_db.success_ratio < high_below:
            severity = max(severity, 2)
            reasons_bn.append(f"আমাদের ডেলিভারি সাফল্যের হার কম ({pct}%)")
            reasons_en.append(f"Low internal delivery success rate ({pct}%)")
        elif own_db.success_ratio < med_below:
            severity = max(severity, 1)
            reasons_bn.append(f"আমাদের ডেলিভারি সাফল্যের হার মাঝারি ({pct}%)")
            reasons_en.append(f"Moderate internal delivery success rate ({pct}%)")

    # 3. 24-hour cross-store velocity
    if own_db.orders_last_24h >= vel_limit:
        severity = max(severity, 2 if own_db.orders_last_24h >= vel_limit + 2 else 1)
        reasons_bn.append(f"গত ২৪ ঘণ্টায় এই নম্বরে {own_db.orders_last_24h}টি অর্ডার হয়েছে")
        reasons_en.append(f"{own_db.orders_last_24h} orders placed with this phone in the last 24h")

    # 4. Courier success ratio (only when >= min_finished finished parcels)
    if courier_finished >= min_finished and courier_rate is not None:
        c_pct = round(courier_rate * 100)
        if courier_rate < high_below:
            severity = max(severity, 2)
            reasons_bn.append(f"কুরিয়ার ডেলিভারি সাফল্যের হার কম ({c_pct}%, {courier_finished} পার্সেল)")
            reasons_en.append(
                f"Low courier delivery success rate ({c_pct}% across {courier_finished} parcels)"
            )
        elif courier_rate < med_below:
            severity = max(severity, 1)
            reasons_bn.append(f"কুরিয়ার ডেলিভারি সাফল্যের হার মাঝারি ({c_pct}%, {courier_finished} পার্সেল)")
            reasons_en.append(
                f"Moderate courier success rate ({c_pct}% across {courier_finished} parcels)"
            )

    if severity >= 2:
        return "high", False, reasons_bn, reasons_en
    if severity == 1:
        return "medium", False, reasons_bn, reasons_en

    # Neither high nor medium — if we have enough finished parcels, mark low; else unknown
    if own_finished >= 1 or courier_finished >= min_finished:
        if own_db.delivered > 0:
            reasons_bn.append(f"আমাদের সিস্টেমে {own_db.delivered}টি সফল ডেলিভারি আছে")
            reasons_en.append(f"{own_db.delivered} successful delivery(ies) in our history")
        if courier_finished >= min_finished and courier_rate is not None:
            c_pct = round(courier_rate * 100)
            reasons_bn.append(f"কুরিয়ার সাফল্যের হার ভালো ({c_pct}%)")
            reasons_en.append(f"Good courier delivery success rate ({c_pct}%)")
        return "low", False, reasons_bn, reasons_en

    return (
        "unknown",
        own_db.total_orders == 0,
        ["পর্যাপ্ত ডেলিভারি তথ্য এখনো নেই"],
        ["Not enough finished parcels yet to score"],
    )


async def assess_phone_risk(
    db: AsyncSession,
    phone_raw: str | None,
    *,
    refresh_courier: bool = False,
    actor: User | None = None,
    include_raw_courier: bool = False,
) -> AdminOrderRiskRead:
    """Assess customer phone risk (fail-open on courier errors; masks phone in logs/audit)."""
    ds_settings = await dropshipping_service.get_settings_row(db)
    canonical, _variants = normalize_bd_phone_candidates(phone_raw)
    has_phone = bool(canonical)

    own_db = await compute_own_db_summary(db, canonical) if has_phone else OwnDbRiskSummary()

    courier: CourierCheck | None = None
    if has_phone:
        try:
            if refresh_courier and not _cb_is_open("courier_refresh"):
                courier = await refresh_courier_check(db, canonical)
                _cb_record_success("courier_refresh")
            else:
                courier = await read_courier_check(db, canonical)
        except Exception as exc:  # noqa: BLE001
            _cb_record_failure("courier_refresh")
            logger.warning(
                "risk_courier_lookup_failed",
                phone_masked=mask_phone(canonical),
                error_type=type(exc).__name__,
            )
            courier = None

    # Respect configurable retention window on cached courier results
    if courier is not None and courier.checked_at is not None:
        retention = timedelta(hours=max(1, int(ds_settings.risk_cache_retention_hours)))
        checked_utc = (
            courier.checked_at.replace(tzinfo=UTC)
            if courier.checked_at.tzinfo is None
            else courier.checked_at
        )
        if datetime.now(UTC) - checked_utc > retention:
            courier = None

    level, is_new, reasons_bn, reasons_en = score_risk(
        own_db=own_db,
        courier=courier,
        ds_settings=ds_settings,
        has_phone=has_phone,
    )
    courier_finished = (
        int(courier.totals.delivered or 0) + int(courier.totals.returned_or_cancelled or 0)
        if courier is not None
        else 0
    )

    if actor is not None and has_phone:
        await audit_service.record(
            db,
            actor_id=actor.id,
            action="order_risk.lookup",
            target_type="customer_phone",
            target_id=mask_phone(canonical),
            metadata={
                "phone_masked": mask_phone(canonical),
                "risk_level": level,
                "refresh_courier": refresh_courier,
            },
        )
        await db.commit()

    return AdminOrderRiskRead(
        risk_level=level,
        is_new_customer=is_new,
        call_first=level in {"medium", "high"},
        advance_required=level == "high" and bool(ds_settings.risk_require_advance_on_high),
        reasons_bn=reasons_bn,
        reasons_en=reasons_en,
        own_db=own_db,
        courier_success_rate=courier.totals.success_rate if courier is not None else None,
        courier_finished_parcels=courier_finished,
        courier_checked_at=courier.checked_at if courier is not None else None,
        courier_check=courier if include_raw_courier else None,
    )


async def assess_phone_risk_for_partner(
    db: AsyncSession,
    phone_raw: str | None,
    *,
    refresh_courier: bool = False,
    actor: User | None = None,
    allow_offline_draft: bool = False,
) -> PartnerOrderRiskRead:
    """Partner-safe risk view: enforces B-06 own-phone guard & shared daily refresh quota."""
    if actor is not None and phone_raw and phone_raw.strip():
        from app.core.config import settings as app_settings
        from app.services import dropship_order_service

        canonical, _ = normalize_bd_phone_candidates(phone_raw)
        if canonical and not allow_offline_draft:
            await dropship_order_service._enforce_partner_phone_ownership(db, actor, canonical)
        if refresh_courier:
            dropship_order_service._consume_fraud_refresh_quota(
                actor.id, app_settings.dropship_fraud_refresh_per_day
            )

    full = await assess_phone_risk(
        db,
        phone_raw,
        refresh_courier=refresh_courier,
        actor=actor,
        include_raw_courier=False,
    )
    return PartnerOrderRiskRead(
        risk_level=full.risk_level,
        is_new_customer=full.is_new_customer,
        call_first=full.call_first,
        advance_required=full.advance_required,
        reasons_bn=full.reasons_bn,
        reasons_en=full.reasons_en,
        own_db=full.own_db,
        courier_success_rate=full.courier_success_rate,
        courier_finished_parcels=full.courier_finished_parcels,
        courier_checked_at=full.courier_checked_at,
    )


async def enforce_high_risk_advance_policy(
    db: AsyncSession,
    order: Order,
    *,
    pending_paid_amount: int | None = None,
) -> None:
    """When `risk_require_advance_on_high` is enabled, block confirm/send/ship on high-risk orders
    until an advance delivery charge is recorded (`paid_amount > 0` or `advance_amount > 0`) OR an
    admin has recorded an audited override. Never reveals internal risk score to end customers."""
    ds_settings = await dropshipping_service.get_settings_row(db)
    if not ds_settings.risk_require_advance_on_high:
        return
    effective_paid = (
        pending_paid_amount if pending_paid_amount is not None else (order.paid_amount or 0)
    )
    if effective_paid > 0 or (order.advance_amount or 0) > 0:
        return
    if order.risk_advance_override_at is not None:
        return

    assessment = await assess_phone_risk(
        db,
        order.phone,
        refresh_courier=False,
        actor=None,
        include_raw_courier=False,
    )
    if assessment.risk_level == "high":
        raise UnprocessableError(
            "অগ্রিম ডেলিভারি চার্জ জমা না হওয়া পর্যন্ত এই অর্ডার কনফার্ম করা যাবে না "
            "(Advance delivery charge is required before confirming this order, "
            "or an admin must override with a reason).",
            code="high_risk_advance_required",
        )


async def admin_override_risk_advance(
    db: AsyncSession,
    order_id: uuid.UUID,
    *,
    actor: User,
    reason: str,
) -> RiskAdvanceOverrideResponse:
    """Allow an authorized admin to override the high-risk advance gate with an audited reason."""
    clean_reason = reason.strip()
    if len(clean_reason) < 3:
        raise UnprocessableError("Override reason must be at least 3 characters.")

    order = await db.get(Order, order_id)
    if order is None:
        raise NotFoundError("Order not found")

    now = datetime.now(UTC)
    order.risk_advance_override_reason = clean_reason[:500]
    order.risk_advance_override_by = actor.id
    order.risk_advance_override_at = now
    await audit_service.record(
        db,
        actor_id=actor.id,
        action="order.risk_advance_override",
        target_type="order",
        target_id=order.id,
        metadata={
            "order_number": order.number,
            "phone_masked": mask_phone(order.phone),
            "reason": clean_reason[:500],
        },
    )
    await db.commit()
    return RiskAdvanceOverrideResponse(
        order_id=order.id,
        order_number=order.number,
        risk_advance_override_reason=clean_reason[:500],
        risk_advance_override_by=actor.id,
        risk_advance_override_at=now,
    )


async def count_orders_by_phone_24h(db: AsyncSession, phone_raw: str | None) -> int:
    """Quick helper returning 24-hour cross-store order count for a phone."""
    canonical, variants = normalize_bd_phone_candidates(phone_raw)
    if not canonical or not variants:
        return 0
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    return int(
        await db.scalar(
            select(func.count(Order.id)).where(
                or_(*(Order.phone == v for v in variants)),
                Order.created_at >= cutoff,
            )
        )
        or 0
    )
