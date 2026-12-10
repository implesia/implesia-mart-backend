"""Phase 3B expiry reminders, order hold, pending-partner auto-cancel & nightly summary."""

from __future__ import annotations

import contextlib
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.logging import get_logger
from app.models.dropshipper_subscription import (
    DropshipperAccountEvent,
    DropshipperSubscription,
    SubscriptionStatus,
)
from app.models.dropshipping import (
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshippingSettings,
    PayoutRequestStatus,
)
from app.models.order import Order, OrderStatus
from app.models.user import STAFF_ROLES, User
from app.schemas.order import OrderUpdate
from app.services import (
    email_service,
    notification_service,
    push_service,
    storefront_revalidation,
    telegram_notify,
)
from app.services.realtime_hub import realtime_hub

logger = get_logger(__name__)
DHAKA_TZ = ZoneInfo("Asia/Dhaka")


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def parse_reminder_days(csv_str: str | None) -> list[int]:
    """Parse admin-configured CSV reminder days (default [7, 3, 1]), sorted descending."""
    if not csv_str:
        return [7, 3, 1]
    days: set[int] = set()
    for part in csv_str.split(","):
        part = part.strip()
        if part.isdigit():
            val = int(part)
            if 1 <= val <= 60:
                days.add(val)
    return sorted(days, reverse=True) if days else [7, 3, 1]


async def record_account_event(
    db: AsyncSession,
    *,
    dropshipper_id: uuid.UUID,
    event_type: str,
    actor_type: str = "system",
    actor_user_id: uuid.UUID | None = None,
    plan_id: uuid.UUID | None = None,
    amount: int | None = None,
    method: str | None = None,
    reference: str | None = None,
    status: str | None = None,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> DropshipperAccountEvent:
    ev = DropshipperAccountEvent(
        dropshipper_id=dropshipper_id,
        event_type=event_type[:64],
        actor_type=actor_type if actor_type in ("partner", "admin", "system") else "system",
        actor_user_id=actor_user_id,
        occurred_at=occurred_at or datetime.now(UTC),
        plan_id=plan_id,
        amount=amount,
        method=method[:32] if method else None,
        reference=reference[:160] if reference else None,
        status=status[:32] if status else None,
        reason=reason[:500] if reason else None,
        event_metadata=metadata or {},
    )
    db.add(ev)
    await db.flush()
    return ev


def _billing_url() -> str:
    base = settings.admin_base_url.strip().rstrip("/")
    return f"{base}/dropshipper/billing" if base else "/dropshipper/billing"


async def _notify_partner_all_channels(
    db: AsyncSession,
    *,
    user: User | None,
    dropshipper_id: uuid.UUID,
    title_en: str,
    message_en: str,
    title_bn: str,
    message_bn: str,
    url: str = "/dropshipper/billing",
    email_template: str | None = None,
    notif_type: str = "dropshipper_subscription",
) -> None:
    """Send in-app + realtime + web push + email (if SMTP configured) in partner's language."""
    lang = (user.preferred_language if user is not None else None) or "bn"
    use_en = lang == "en"
    chosen_title = title_en if use_en else title_bn
    chosen_msg = message_en if use_en else message_bn

    await notification_service.create_dropshipper_notification(
        db,
        dropshipper_id,
        title=title_en,
        message=message_en,
        title_bn=title_bn,
        message_bn=message_bn,
        notif_type=notif_type,
        url=url,
        commit=False,
    )

    with contextlib.suppress(Exception):
        await realtime_hub.publish(
            f"user:{dropshipper_id}",
            "notification.new",
            {
                "title": chosen_title,
                "message": chosen_msg,
                "type": notif_type,
                "url": url,
            },
        )

    if push_service.is_configured():
        with contextlib.suppress(Exception):
            await push_service.send_push_to_users(
                [dropshipper_id],
                "customer",
                push_service.build_push_payload(
                    title=chosen_title,
                    body=chosen_msg,
                    url=url,
                    tag=notif_type,
                    scope="customer",
                ),
            )

    if email_template and user is not None and user.email and email_service.is_configured():
        with contextlib.suppress(Exception):
            await email_service.send_email(
                to_email=user.email,
                template=email_template,
                language=lang,
                context={
                    "name": user.full_name or "",
                    "title_en": title_en,
                    "title_bn": title_bn,
                    "body_en": message_en,
                    "body_bn": message_bn,
                    "renew_url": _billing_url(),
                },
            )


async def _notify_admins_in_app(
    db: AsyncSession,
    *,
    title: str,
    message: str,
    url: str = "/admin/dropshipping/partners",
) -> None:
    staff_ids = list(
        (
            await db.scalars(
                select(User.id).where(
                    User.is_active.is_(True),
                    User.role.in_(tuple(r.value for r in STAFF_ROLES)),
                )
            )
        ).all()
    )
    for uid in staff_ids:
        await notification_service.create_dropshipper_notification(
            db,
            uid,
            title=title,
            message=message,
            notif_type="admin_dropshipping_alert",
            url=url,
            commit=False,
        )


async def evaluate_subscription_lifecycle(
    db: AsyncSession,
    sub: DropshipperSubscription,
    settings_row: DropshippingSettings,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Single shared lifecycle evaluator used by BOTH lazy resolution AND hourly scheduler.

    Guarantees each pre-expiry reminder (7/3/1d), 'expired today', 'grace ends tomorrow',
    and 'order hold started' is emitted at most once per period.
    """
    counts: dict[str, int] = {
        "reminders_sent": 0,
        "expired_notices": 0,
        "grace_notices": 0,
        "holds_started": 0,
    }
    if sub.current_period_end is None:
        return counts

    plan = sub.plan
    renewal_price = plan.yearly_price if sub.billing_cycle == "yearly" else plan.monthly_price
    if renewal_price <= 0:
        return counts

    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    period_end = _utc(sub.current_period_end)
    grace_days = max(0, settings_row.subscription_grace_days)
    grace_end = (
        _utc(sub.grace_ends_at)
        if sub.grace_ends_at is not None
        else period_end + timedelta(days=grace_days)
    )

    user = await db.get(User, sub.dropshipper_id)
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == sub.dropshipper_id)
    )
    wallet_bal = profile.available_balance if profile is not None else 0
    auto_renew_hint_en = (
        f"Wallet balance: ৳{wallet_bal} (Auto-renew ON — requires ৳{renewal_price})."
        if sub.auto_renew
        else f"Wallet balance: ৳{wallet_bal} (Auto-renew OFF — renew manually before expiry)."
    )
    auto_renew_hint_bn = (
        f"ওয়ালেট ব্যালেন্স: ৳{wallet_bal} (অটো-রিনিউ চালু — প্রয়োজন ৳{renewal_price})।"
        if sub.auto_renew
        else f"ওয়ালেট ব্যালেন্স: ৳{wallet_bal} (অটো-রিনিউ বন্ধ — মেয়াদ শেষ হওয়ার আগে রিনিউ করুন)।"
    )

    # 1. Pre-expiry reminders (active period)
    if now_dt <= period_end:
        rem_sec = (period_end - now_dt).total_seconds()
        days_rem = max(1, int((rem_sec + 86399) // 86400))
        thresholds = parse_reminder_days(settings_row.expiry_reminder_days)

        # Map configured thresholds onto existing warned_7d_at / warned_3d_at / warned_1d_at
        # slots (largest -> 7d, middle -> 3d, smallest -> 1d) so each fires exactly once.
        t_high = thresholds[0] if len(thresholds) >= 1 else 7
        t_mid = thresholds[1] if len(thresholds) >= 2 else 3
        t_low = thresholds[2] if len(thresholds) >= 3 else 1

        trigger_slot: tuple[str, int] | None = None
        if days_rem <= t_low and sub.warned_1d_at is None:
            trigger_slot = ("warned_1d_at", days_rem)
        elif t_low < days_rem <= t_mid and sub.warned_3d_at is None:
            trigger_slot = ("warned_3d_at", days_rem)
        elif t_mid < days_rem <= t_high and sub.warned_7d_at is None:
            trigger_slot = ("warned_7d_at", days_rem)

        if trigger_slot is not None:
            attr_name, d_left = trigger_slot
            setattr(sub, attr_name, now_dt)
            title_en = (
                f"{plan.name} Plan Expires Tomorrow"
                if d_left <= 1
                else f"{plan.name} Plan Expiring in {d_left} Days"
            )
            msg_en = (
                f"Your {plan.name} plan expires in {d_left} day(s). "
                f"{auto_renew_hint_en} Renew now to avoid interruption."
            )
            title_bn = (
                f"{plan.name} প্ল্যান আগামীকাল শেষ হবে"
                if d_left <= 1
                else f"{plan.name} প্ল্যান {d_left} দিন পর শেষ হবে"
            )
            msg_bn = (
                f"আপনার {plan.name} প্ল্যানের মেয়াদ {d_left} দিন পর শেষ হবে। "
                f"{auto_renew_hint_bn} নিরবচ্ছিন্ন সেবার জন্য এখনই রিনিউ করুন।"
            )
            await _notify_partner_all_channels(
                db,
                user=user,
                dropshipper_id=sub.dropshipper_id,
                title_en=title_en,
                message_en=msg_en,
                title_bn=title_bn,
                message_bn=msg_bn,
                email_template="plan_expiry_reminder",
            )
            slot_key = attr_name.replace("warned_", "").replace("_at", "")
            await record_account_event(
                db,
                dropshipper_id=sub.dropshipper_id,
                event_type=f"plan_expiry_reminder_{slot_key}",
                plan_id=plan.id,
                status=sub.status,
                metadata={"days_remaining": d_left, "wallet_balance": wallet_bal},
                occurred_at=now_dt,
            )
            counts["reminders_sent"] += 1
        return counts

    # 2. Grace period: "expired today" + "grace ends tomorrow"
    if now_dt <= grace_end:
        if sub.status != SubscriptionStatus.GRACE.value:
            sub.status = SubscriptionStatus.GRACE.value
            sub.grace_ends_at = grace_end

        if sub.warned_expired_at is None:
            sub.warned_expired_at = now_dt
            title_en = f"{plan.name} Plan Expired Today"
            msg_en = (
                f"Your {plan.name} plan expired today. You are in a {grace_days}-day grace period. "
                f"{auto_renew_hint_en}"
            )
            title_bn = f"{plan.name} প্ল্যানের মেয়াদ আজ শেষ হয়েছে"
            msg_bn = (
                f"আপনার {plan.name} প্ল্যানের মেয়াদ আজ শেষ হয়েছে। "
                f"আপনি {grace_days} দিনের গ্রেস পিরিয়ডে আছেন। "
                f"{auto_renew_hint_bn}"
            )
            await _notify_partner_all_channels(
                db,
                user=user,
                dropshipper_id=sub.dropshipper_id,
                title_en=title_en,
                message_en=msg_en,
                title_bn=title_bn,
                message_bn=msg_bn,
                email_template="plan_expired",
            )
            await record_account_event(
                db,
                dropshipper_id=sub.dropshipper_id,
                event_type="plan_expired_notice",
                plan_id=plan.id,
                status=SubscriptionStatus.GRACE.value,
                metadata={"grace_ends_at": grace_end.isoformat()},
                occurred_at=now_dt,
            )
            counts["expired_notices"] += 1

        grace_rem_hours = (grace_end - now_dt).total_seconds() / 3600.0
        if grace_rem_hours <= 24.0 and sub.warned_grace_last_day_at is None:
            sub.warned_grace_last_day_at = now_dt
            title_en = f"{plan.name} Grace Period Ends Tomorrow"
            msg_en = (
                f"Your {plan.name} grace period ends within 24 hours. "
                f"{auto_renew_hint_en} Renew immediately to keep your store active."
            )
            title_bn = f"{plan.name} গ্রেস পিরিয়ড আগামীকাল শেষ হবে"
            msg_bn = (
                f"আপনার {plan.name} গ্রেস পিরিয়ড ২৪ ঘণ্টার মধ্যে শেষ হবে। "
                f"{auto_renew_hint_bn} দ্রুত রিনিউ করুন।"
            )
            await _notify_partner_all_channels(
                db,
                user=user,
                dropshipper_id=sub.dropshipper_id,
                title_en=title_en,
                message_en=msg_en,
                title_bn=title_bn,
                message_bn=msg_bn,
                email_template="plan_grace_ending",
            )
            await record_account_event(
                db,
                dropshipper_id=sub.dropshipper_id,
                event_type="plan_grace_ending_notice",
                plan_id=plan.id,
                status=SubscriptionStatus.GRACE.value,
                occurred_at=now_dt,
            )
            counts["grace_notices"] += 1
        return counts

    # 3. Past grace period
    if sub.status != SubscriptionStatus.EXPIRED.value:
        sub.status = SubscriptionStatus.EXPIRED.value
        storefront_revalidation.mark_plan_changed(db, dropshipper_id=sub.dropshipper_id)

    if (
        settings_row.subscription_expiry_policy == "hold_new_orders"
        and not settings_row.launch_free_mode
        and not sub.order_hold_active
    ):
        sub.order_hold_active = True
        sub.order_hold_started_at = now_dt
        storefront_revalidation.mark_plan_changed(db, dropshipper_id=sub.dropshipper_id)
        await record_account_event(
            db,
            dropshipper_id=sub.dropshipper_id,
            event_type="order_hold_started",
            plan_id=plan.id,
            status="hold",
            reason="Subscription expired past grace period under hold_new_orders policy",
            occurred_at=now_dt,
        )
        await _notify_partner_all_channels(
            db,
            user=user,
            dropshipper_id=sub.dropshipper_id,
            title_en="New Orders Paused — Subscription Expired",
            message_en=(
                f"Your {plan.name} plan grace period ended, so new storefront and offline orders "
                "are temporarily paused. Existing in-flight orders and wallet withdrawals continue "
                "normally. Renew anytime to resume immediately."
            ),
            title_bn="নতুন অর্ডার সাময়িকভাবে স্থগিত — প্ল্যানের মেয়াদ শেষ",
            message_bn=(
                f"আপনার {plan.name} প্ল্যানের গ্রেস পিরিয়ড শেষ হওয়ায় নতুন স্টোরফ্রন্ট ও অফলাইন অর্ডার "
                "সাময়িকভাবে বন্ধ আছে। চলমান অর্ডার ও টাকা উত্তোলন স্বাভাবিকভাবে চালু থাকবে। "
                "রিনিউ করলেই সাথে সাথে পুনরায় চালু হবে।"
            ),
            email_template="order_hold_started",
        )
        if sub.order_hold_notified_admin_at is None:
            sub.order_hold_notified_admin_at = now_dt
            shop_label = profile.shop_name if profile is not None else str(sub.dropshipper_id)
            await _notify_admins_in_app(
                db,
                title=f"Partner On Order Hold: {shop_label}",
                message=(
                    f"{shop_label} ({plan.name} plan) entered new-order hold after grace expiry."
                ),
            )
            if telegram_notify.enabled():
                msg = (
                    f"<b>Partner Order Hold Started</b>\n"
                    f"Shop: {telegram_notify.escape_html(shop_label)}\n"
                    f"Plan: {telegram_notify.escape_html(plan.name)}\n"
                    f"Status: New orders paused; in-flight orders continue normally."
                )
                with contextlib.suppress(Exception):
                    await telegram_notify.send_message(f"hold:{sub.id}", msg)
        counts["holds_started"] += 1

    return counts


async def release_order_hold_if_active(
    db: AsyncSession,
    sub: DropshipperSubscription,
    *,
    actor_type: str = "partner",
    actor_user_id: uuid.UUID | None = None,
    reason: str = "Subscription renewed",
) -> bool:
    """Clear order hold immediately on renewal or manual payment approval."""
    was_held = bool(sub.order_hold_active)
    sub.order_hold_active = False
    sub.order_hold_started_at = None
    sub.order_hold_notified_admin_at = None
    sub.warned_expired_at = None
    sub.warned_grace_last_day_at = None
    if was_held:
        from app.services import storefront_revalidation

        storefront_revalidation.mark_plan_changed(db, dropshipper_id=sub.dropshipper_id)
        await record_account_event(
            db,
            dropshipper_id=sub.dropshipper_id,
            event_type="order_hold_released",
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            plan_id=sub.plan_id,
            status="active",
            reason=reason,
        )
    return was_held


async def is_partner_on_order_hold(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> tuple[bool, DropshipperProfile | None]:
    """Return (on_hold, profile). Launch mode ON never holds."""
    settings_row = await db.get(DropshippingSettings, 1)
    if settings_row is None or settings_row.launch_free_mode:
        return False, None
    if settings_row.subscription_expiry_policy != "hold_new_orders":
        return False, None

    sub = (
        await db.execute(
            select(DropshipperSubscription)
            .options(selectinload(DropshipperSubscription.plan))
            .where(DropshipperSubscription.dropshipper_id == dropshipper_id)
        )
    ).scalar_one_or_none()
    if sub is None:
        return False, None

    await evaluate_subscription_lifecycle(db, sub, settings_row, now=now)
    if not sub.order_hold_active:
        return False, None

    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == dropshipper_id)
    )
    return True, profile


# ---------------------------------------------------------------------------
# Scheduled Job Handlers (Tasks 2, 4, 5)
# ---------------------------------------------------------------------------


async def run_plan_expiry_reminders_job(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    batch_size: int = 500,
) -> dict[str, int]:
    """Hourly job: evaluate candidate paid subscriptions for auto-renew, reminders, grace & hold.

    Filters to subscriptions whose period_end / grace_ends_at falls within the active
    reminder/expiry window (or already in grace/expired) and iterates via keyset pagination
    in batches of 500 with a commit per batch (A-11, A-12).
    """
    from sqlalchemy import or_

    from app.services import dropship_subscription_service

    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    step = max(1, int(batch_size))
    settings_row = await db.get(DropshippingSettings, 1)
    if settings_row is None:
        settings_row = DropshippingSettings(id=1)
        db.add(settings_row)
        await db.flush()

    reminder_horizon = now_dt + timedelta(days=8)
    grace_horizon = now_dt + timedelta(days=2)
    candidate_cond = or_(
        DropshipperSubscription.current_period_end <= reminder_horizon,
        DropshipperSubscription.grace_ends_at <= grace_horizon,
        DropshipperSubscription.status.in_(
            (SubscriptionStatus.GRACE.value, SubscriptionStatus.EXPIRED.value)
        ),
    )

    totals = {
        "checked": 0,
        "batches": 0,
        "auto_renewed": 0,
        "reminders_sent": 0,
        "expired_notices": 0,
        "grace_notices": 0,
        "holds_started": 0,
    }
    last_id: uuid.UUID | None = None
    while True:
        stmt = (
            select(DropshipperSubscription)
            .options(selectinload(DropshipperSubscription.plan))
            .where(
                DropshipperSubscription.current_period_end.is_not(None),
                candidate_cond,
            )
            .order_by(DropshipperSubscription.id.asc())
            .limit(step)
        )
        if last_id is not None:
            stmt = stmt.where(DropshipperSubscription.id > last_id)
        batch = list((await db.scalars(stmt)).all())
        if not batch:
            break
        totals["batches"] += 1
        changed_partner_ids: list[uuid.UUID] = []
        for sub in batch:
            last_id = sub.id
            totals["checked"] += 1
            prev_status = sub.status
            period_end = _utc(sub.current_period_end) if sub.current_period_end else None
            if period_end is not None and now_dt > period_end and sub.auto_renew:
                renewed = await dropship_subscription_service.try_auto_renew_subscription(
                    db, sub, settings_row, now=now_dt
                )
                if renewed:
                    totals["auto_renewed"] += 1
                    changed_partner_ids.append(sub.dropshipper_id)
                    continue
            res = await evaluate_subscription_lifecycle(db, sub, settings_row, now=now_dt)
            for k in ("reminders_sent", "expired_notices", "grace_notices", "holds_started"):
                totals[k] += res[k]
            if sub.status != prev_status or res["expired_notices"] > 0 or res["holds_started"] > 0:
                changed_partner_ids.append(sub.dropshipper_id)
        if changed_partner_ids:
            from app.services import storefront_revalidation

            for uid in changed_partner_ids:
                storefront_revalidation.mark_plan_changed(db, dropshipper_id=uid)
        await db.commit()
        if len(batch) < step:
            break

    return totals


async def run_admin_expiry_digest_job(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Daily digest for admins listing subscriptions expiring in the next 7 days."""
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    horizon = now_dt + timedelta(days=7)

    subs = list(
        (
            await db.scalars(
                select(DropshipperSubscription)
                .options(selectinload(DropshipperSubscription.plan))
                .where(
                    DropshipperSubscription.current_period_end.is_not(None),
                    DropshipperSubscription.current_period_end >= now_dt,
                    DropshipperSubscription.current_period_end <= horizon,
                )
            )
        ).all()
    )
    if not subs:
        return {"expiring_7d": 0, "notified_admins": 0}

    lines: list[str] = []
    for sub in subs[:25]:
        prof = await db.scalar(
            select(DropshipperProfile).where(DropshipperProfile.user_id == sub.dropshipper_id)
        )
        name = prof.shop_name if prof is not None else str(sub.dropshipper_id)
        end_dhaka = (
            _utc(sub.current_period_end).astimezone(DHAKA_TZ).strftime("%d %b %Y")
            if sub.current_period_end
            else "—"
        )
        lines.append(f"• {name} ({sub.plan.name}) — expires {end_dhaka}")

    summary = f"{len(subs)} partner subscription(s) expiring within 7 days:\n" + "\n".join(lines)
    await _notify_admins_in_app(
        db,
        title=f"Daily Expiry Digest ({len(subs)} Expiring Soon)",
        message=summary,
        url="/admin/dropshipping/plans",
    )
    await db.commit()
    return {"expiring_7d": len(subs), "notified_admins": 1}


async def run_pending_partner_orders_job(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Hourly job: 24h awaiting-partner reminder & configurable auto-cancel (default 48h)."""
    from app.services import order_service

    settings_row = await db.get(DropshippingSettings, 1)
    remind_hours = max(1, settings_row.pending_partner_remind_hours if settings_row else 24)
    cancel_hours = max(
        remind_hours + 1,
        settings_row.pending_partner_autocancel_hours if settings_row else 48,
    )
    now_dt = _utc(now) if now is not None else datetime.now(UTC)

    pending_orders = list(
        (
            await db.scalars(
                select(Order).where(
                    Order.dropshipper_id.is_not(None),
                    Order.partner_fulfillment_status == "pending_partner",
                    Order.status == OrderStatus.NEW.value,
                )
            )
        ).all()
    )

    from app.models.order import ActivityAction, OrderActivity
    from app.services import dropship_notification_service, dropship_routing_service

    held_ids = await dropship_routing_service.get_orders_held_for_admin_review(
        db, [o.id for o in pending_orders]
    )
    day_bucket = now_dt.strftime("%Y-%m-%d")
    is_pg = db.bind is not None and db.bind.dialect.name != "sqlite"

    async def _already_reminded_today_or_recent(oid: uuid.UUID) -> bool:
        rem_rows = (
            (
                await db.execute(
                    select(OrderActivity.detail).where(
                        OrderActivity.order_id == oid,
                        OrderActivity.action == ActivityAction.NOTE_CHANGED.value,
                    )
                )
            )
            .scalars()
            .all()
        )
        for detail in rem_rows:
            if not isinstance(detail, dict):
                continue
            if detail.get("admin_review_reminder_day") == day_bucket:
                return True
            if detail.get("admin_review_reminded_24h") is True:
                raw_ts = detail.get("reminded_at")
                if isinstance(raw_ts, str):
                    with contextlib.suppress(ValueError):
                        prev_dt = _utc(datetime.fromisoformat(raw_ts))
                        if (now_dt - prev_dt).total_seconds() < remind_hours * 3600:
                            return True
        return False

    reminded = 0
    admin_reminded = 0
    cancelled = 0
    for order in pending_orders:
        age_hours = (now_dt - _utc(order.created_at)).total_seconds() / 3600.0
        if order.dropshipper_id is None:
            continue
        order_id = order.id
        order_number = order.number
        dropshipper_id = order.dropshipper_id

        # Orders held for admin pricing review must NEVER be auto-cancelled;
        # instead repeat one admin reminder every 24h until approved (deduped per day,
        # safe against overlapping job runs via row lock + re-check).
        if order_id in held_ids:
            if age_hours >= remind_hours:
                if is_pg:
                    locked_id = await db.scalar(
                        select(Order.id)
                        .where(Order.id == order_id)
                        .with_for_update(skip_locked=True)
                    )
                    if locked_id is None:
                        continue
                if not await dropship_routing_service.is_order_held_for_admin_review(db, order_id):
                    continue
                if not await _already_reminded_today_or_recent(order_id):
                    shop_label = order.white_label_shop_name or "Partner Store"
                    await dropship_notification_service.notify_admin_dropship_event(
                        db,
                        event_type="storefront_pricing_review_reminder",
                        title=(
                            f"Reminder: Order #{order_number} still needs pricing review "
                            f"({int(age_hours)}h+)"
                        ),
                        body=(
                            f"Storefront order #{order_number} from {shop_label} has been held "
                            f"for admin pricing review for {int(age_hours)}h+ and was skipped "
                            f"from auto-cancel. Please review and approve or cancel."
                        ),
                        telegram_lines=[
                            f"Order: #{order_number}",
                            f"Shop: {shop_label}",
                            f"Held for: {int(age_hours)}h+ (skipped auto-cancel; needs review)",
                        ],
                        admin_path=f"/admin/orders/{order_number}",
                        entity_id=f"{order_id}:{day_bucket}",
                    )
                    order_service.log_activity(
                        db,
                        order_id,
                        None,
                        ActivityAction.NOTE_CHANGED.value,
                        f"Sent 24h admin reminder ({day_bucket}) for pending pricing review hold",
                        {
                            "admin_review_reminded_24h": True,
                            "admin_review_reminder_day": day_bucket,
                            "reminded_at": now_dt.isoformat(),
                        },
                    )
                    await db.flush()
                    admin_reminded += 1
            continue

        if age_hours >= cancel_hours:
            try:
                await order_service.update_order(
                    db,
                    order_id,
                    OrderUpdate(status=OrderStatus.CANCELLED),
                    actor=None,
                )
                user = await db.get(User, dropshipper_id)
                await _notify_partner_all_channels(
                    db,
                    user=user,
                    dropshipper_id=dropshipper_id,
                    title_en=f"Order #{order_number} Auto-Cancelled ({cancel_hours}h Timeout)",
                    message_en=(
                        f"Order #{order_number} was not confirmed within {cancel_hours} hours and "
                        "has been automatically cancelled. Stock and coupon (if any) were restored."
                    ),
                    title_bn=(
                        f"অর্ডার #{order_number} স্বয়ংক্রিয়ভাবে বাতিল হয়েছে ({cancel_hours} ঘণ্টা অতিক্রান্ত)"
                    ),
                    message_bn=(
                        f"অর্ডার #{order_number} {cancel_hours} ঘণ্টার মধ্যে কনফার্ম না হওয়ায় "
                        "স্বয়ংক্রিয়ভাবে বাতিল করা হয়েছে। স্টক ও কুপন পুনরুদ্ধার করা হয়েছে।"
                    ),
                    url=f"/dropshipper/orders?order={order_number}",
                    notif_type="dropshipper_order",
                )
                cancelled += 1
            except Exception as exc:
                logger.warning(
                    "pending_partner_autocancel_failed",
                    order_number=order_number,
                    error=type(exc).__name__,
                    detail=str(exc)[:240],
                )
        elif age_hours >= remind_hours and order.partner_reminded_24h_at is None:
            user = await db.get(User, dropshipper_id)
            order.partner_reminded_24h_at = now_dt
            await _notify_partner_all_channels(
                db,
                user=user,
                dropshipper_id=order.dropshipper_id,
                title_en=f"Action Needed: Confirm Order #{order.number}",
                message_en=(
                    f"Order #{order.number} has been waiting for {remind_hours}+ hours. "
                    f"Confirm & send it to Implesia before it auto-cancels at {cancel_hours} hours."
                ),
                title_bn=f"অর্ডার #{order.number} কনফার্ম করুন",
                message_bn=(
                    f"অর্ডার #{order.number} {remind_hours} ঘণ্টার বেশি সময় ধরে অপেক্ষায় আছে। "
                    f"{cancel_hours} ঘণ্টা পূর্ণ হলে স্বয়ংক্রিয়ভাবে বাতিল হয়ে যাবে — এখনই কনফার্ম করুন।"
                ),
                url=f"/dropshipper/orders?order={order.number}&action=confirm",
                notif_type="dropshipper_order",
            )
            reminded += 1

    await db.commit()
    return {
        "checked": len(pending_orders),
        "reminded_24h": reminded,
        "admin_reminded_24h": admin_reminded,
        "auto_cancelled": cancelled,
    }


async def build_nightly_summary_text(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> tuple[str, dict[str, int]]:
    """Build nightly Telegram HTML summary in Asia/Dhaka time."""
    now_dt = _utc(now) if now is not None else datetime.now(UTC)
    dhaka_now = now_dt.astimezone(DHAKA_TZ)
    day_start_dhaka = dhaka_now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_start_utc = day_start_dhaka.astimezone(UTC)

    # 1. Today's orders & revenue (non-cancelled/returned)
    today_orders = list(
        (
            await db.scalars(
                select(Order).where(
                    Order.created_at >= day_start_utc,
                    Order.status.not_in((OrderStatus.CANCELLED.value, OrderStatus.RETURNED.value)),
                )
            )
        ).all()
    )
    today_count = len(today_orders)
    today_revenue = sum(int(o.total or 0) for o in today_orders)

    # 2. Ready-to-pack packing list (confirmed + packed orders going to Implesia)
    pack_orders = list(
        (
            await db.scalars(
                select(Order)
                .options(selectinload(Order.items))
                .where(
                    Order.status.in_((OrderStatus.CONFIRMED.value, OrderStatus.PACKED.value)),
                    or_(
                        Order.dropshipper_id.is_(None),
                        Order.partner_fulfillment_status == "sent_to_implesia",
                        Order.partner_fulfillment_status.is_(None),
                    ),
                )
            )
        ).all()
    )
    item_qty: Counter[str] = Counter()
    for o in pack_orders:
        for it in o.items:
            item_qty[it.title] += int(it.quantity)

    # 3. Dropship pending counts
    pending_partner_count = int(
        await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id.is_not(None),
                Order.partner_fulfillment_status == "pending_partner",
                Order.status == OrderStatus.NEW.value,
            )
        )
        or 0
    )
    pending_payouts = int(
        await db.scalar(
            select(func.count(DropshipperPayoutRequest.id)).where(
                DropshipperPayoutRequest.status == PayoutRequestStatus.PENDING.value
            )
        )
        or 0
    )
    pending_apps = int(
        await db.scalar(
            select(func.count(DropshipperProfile.id)).where(
                DropshipperProfile.status == DropshipperStatus.PENDING.value
            )
        )
        or 0
    )

    # 4. Subscriptions expiring in 3 days & partners on hold
    horizon_3d = now_dt + timedelta(days=3)
    expiring_3d = int(
        await db.scalar(
            select(func.count(DropshipperSubscription.id)).where(
                DropshipperSubscription.current_period_end.is_not(None),
                DropshipperSubscription.current_period_end >= now_dt,
                DropshipperSubscription.current_period_end <= horizon_3d,
            )
        )
        or 0
    )
    partners_on_hold = int(
        await db.scalar(
            select(func.count(DropshipperSubscription.id)).where(
                DropshipperSubscription.order_hold_active.is_(True)
            )
        )
        or 0
    )

    date_label = dhaka_now.strftime("%d %b %Y")
    lines = [
        f"<b>Implesia Mart — Nightly Summary ({date_label})</b>",
        f"Today's Orders: <b>{today_count}</b> · Revenue: <b>৳{today_revenue:,}</b>",
        f"Ready to Pack: <b>{len(pack_orders)}</b> order(s)",
    ]
    if item_qty:
        lines.append("<b>Packing List:</b>")
        for title, qty in item_qty.most_common(15):
            lines.append(f"• {telegram_notify.escape_html(title)} x {qty}")
    lines.extend(
        [
            "",
            "<b>Dropshipping Operations:</b>",
            f"• Awaiting-partner orders: <b>{pending_partner_count}</b>",
            f"• Pending payouts: <b>{pending_payouts}</b> · "
            f"Pending applications: <b>{pending_apps}</b>",
            f"• Subscriptions expiring in 3d: <b>{expiring_3d}</b> · "
            f"Partners on hold: <b>{partners_on_hold}</b>",
        ]
    )

    counts = {
        "today_orders": today_count,
        "today_revenue": today_revenue,
        "ready_to_pack_orders": len(pack_orders),
        "pending_partner_orders": pending_partner_count,
        "pending_payouts": pending_payouts,
        "pending_applications": pending_apps,
        "expiring_3d": expiring_3d,
        "partners_on_hold": partners_on_hold,
    }
    return "\n".join(lines), counts


async def run_nightly_telegram_summary_job(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Send nightly summary to existing Telegram order chats."""
    text, counts = await build_nightly_summary_text(db, now=now)
    sent = 0
    if telegram_notify.enabled():
        now_dt = _utc(now) if now is not None else datetime.now(UTC)
        date_key = now_dt.astimezone(DHAKA_TZ).strftime("%Y-%m-%d")
        await telegram_notify.send_message(f"summary:{date_key}", text)
        sent = 1
    counts["telegram_sent"] = sent
    return counts
