"""Central dropshipping admin & partner notifications, badges, and preferences (Phase 3A).

Order routing alerts (auto-forward, pending partner confirm, partner-confirmed,
offline order) remain owned by ``dropship_routing_service.py`` and are not altered here.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from html import escape as html_escape
from typing import Any, Literal

import aiosmtplib
from fastapi import BackgroundTasks
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.models.dropshipper_subscription import DropshipperPlanPaymentRequest, PlanPaymentStatus
from app.models.dropshipping import (
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperTopupRequest,
    PayoutRequestStatus,
    TopupRequestStatus,
)
from app.models.order import Order
from app.models.user import User
from app.services import notification_service, push_service, telegram_notify
from app.services.realtime_hub import STAFF_DROPSHIPPING_CHANNEL, realtime_hub

logger = get_logger("dropship_notifications")

NotificationCategory = Literal[
    "order_updates",
    "incomplete_checkouts",
    "store_updates",
    "money_payouts",
    "account_security",
]

LOCKED_CATEGORIES: frozenset[str] = frozenset({"money_payouts", "account_security"})
ALL_CATEGORIES: tuple[NotificationCategory, ...] = (
    "order_updates",
    "incomplete_checkouts",
    "store_updates",
    "money_payouts",
    "account_security",
)

_RTO_ALERT_COOLDOWN = timedelta(hours=24)
_bg_tasks: set[asyncio.Task[Any]] = set()


def default_partner_preferences() -> dict[str, dict[str, bool]]:
    """Default channel preferences per notification category."""
    return {
        "order_updates": {"in_app": True, "push": True, "email": False},
        "incomplete_checkouts": {"in_app": True, "push": True, "email": False},
        "store_updates": {"in_app": True, "push": True, "email": False},
        "money_payouts": {"in_app": True, "push": True, "email": True},
        "account_security": {"in_app": True, "push": True, "email": False},
    }


def resolve_partner_preferences(
    raw: dict[str, Any] | None,
) -> dict[str, dict[str, bool]]:
    """Normalize stored preferences; money & security categories are ALWAYS ON."""
    resolved = default_partner_preferences()
    if isinstance(raw, dict):
        for cat in ALL_CATEGORIES:
            if cat in LOCKED_CATEGORIES:
                continue
            entry = raw.get(cat)
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("in_app"), bool):
                resolved[cat]["in_app"] = entry["in_app"]
            if isinstance(entry.get("push"), bool):
                resolved[cat]["push"] = entry["push"]
    # Strictly lock money & security alerts ON regardless of stored values.
    resolved["money_payouts"] = {"in_app": True, "push": True, "email": True}
    resolved["account_security"] = {"in_app": True, "push": True, "email": False}
    return resolved


def preferences_response_payload(
    raw: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Build structured preference items for GET/PATCH notification-preferences."""
    resolved = resolve_partner_preferences(raw)
    return [
        {
            "category": cat,
            "in_app": resolved[cat]["in_app"],
            "push": resolved[cat]["push"],
            "email": resolved[cat]["email"],
            "locked": cat in LOCKED_CATEGORIES,
        }
        for cat in ALL_CATEGORIES
    ]


# ---------------------------------------------------------------------------
# Email helper for important partner money events (when SMTP is configured)
# ---------------------------------------------------------------------------


async def send_partner_money_email(
    *,
    to_email: str,
    subject: str,
    text: str,
    language: str = "bn",
) -> bool:
    """Send a bilingual money-event email to a partner when SMTP_HOST is set.

    Never raises and never logs SMTP credentials.
    """
    smtp_host = settings.smtp_host.strip()
    if not smtp_host or not to_email.strip():
        return False

    brand = html_escape(settings.email_from_name or "Implesia Mart")
    safe_subject = html_escape(subject)
    safe_body = html_escape(text).replace("\n", "<br />")
    html = (
        f'<!DOCTYPE html><html lang="{language}"><head><meta charset="utf-8" />'
        f"<title>{safe_subject}</title></head>"
        '<body style="margin:0;padding:24px;background:#f8fafc;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
        'color:#0f172a;">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;'
        'border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">'
        '<div style="background:#0f172a;color:#ffffff;padding:16px 24px;'
        f'font-size:17px;font-weight:700;">{brand}</div>'
        f'<div style="padding:24px;line-height:1.6;font-size:15px;">{safe_body}</div>'
        "</div></body></html>"
    )

    msg = EmailMessage()
    msg["From"] = formataddr((settings.email_from_name, settings.email_from))
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(text, subtype="plain", charset="utf-8")
    msg.add_alternative(html, subtype="html", charset="utf-8")

    smtp_user = settings.smtp_user.strip()
    raw_pw = settings.smtp_password
    smtp_password = (
        raw_pw.get_secret_value() if hasattr(raw_pw, "get_secret_value") else str(raw_pw)
    )
    use_tls_direct = settings.smtp_port == 465 and settings.smtp_tls
    start_tls = settings.smtp_tls and not use_tls_direct

    try:
        await aiosmtplib.send(
            msg,
            hostname=smtp_host,
            port=settings.smtp_port,
            username=smtp_user or None,
            password=smtp_password or None,
            use_tls=use_tls_direct,
            start_tls=start_tls,
            timeout=10.0,
        )
        return True
    except Exception as exc:
        logger.error(
            "partner_money_email_failed",
            error_type=type(exc).__name__,
            smtp_host=smtp_host,
        )
        return False


def _schedule_partner_money_email(
    background: BackgroundTasks | None,
    *,
    to_email: str | None,
    subject: str,
    text: str,
    language: str,
) -> None:
    if not to_email or not settings.smtp_host.strip():
        return
    if background is not None:
        background.add_task(
            send_partner_money_email,
            to_email=to_email,
            subject=subject,
            text=text,
            language=language,
        )
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(
        send_partner_money_email(
            to_email=to_email,
            subject=subject,
            text=text,
            language=language,
        )
    )
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


# ---------------------------------------------------------------------------
# Task 1: Admin Dropshipping Alerts (Telegram + Staff Web Push + Realtime)
# ---------------------------------------------------------------------------


async def notify_admin_dropship_event(
    db: AsyncSession,
    *,
    event_type: str,
    title: str,
    body: str,
    telegram_lines: list[str] | None = None,
    admin_path: str = "/admin/dropshipping",
    entity_id: str | None = None,
    background: BackgroundTasks | None = None,
) -> None:
    """Dispatch a dropshipping admin alert across Telegram, Web Push, and Realtime."""
    event_id = str(uuid.uuid4())
    event_key = (
        f"dropship:{event_type}:{entity_id or 'alert'}:{event_id[:8]}"
        if event_type == "application_submitted"
        else f"dropship:{event_type}:{entity_id or event_id[:8]}"
    )

    # 1. Telegram (TELEGRAM_DROPSHIP_CHAT_IDS -> fallback TELEGRAM_CHAT_IDS)
    telegram_notify.schedule_dropship_admin_alert(
        background,
        event_key=event_key,
        title=title,
        lines=telegram_lines or [body],
        admin_path=admin_path,
    )

    # 2. Staff Web Push (only staff with "dropshipping" read permission)
    if push_service.is_configured():
        with contextlib.suppress(Exception):
            staff_ids = await push_service.staff_ids_with_module_read(db, "dropshipping")
            if staff_ids:
                push_service.schedule_push_to_users(
                    background,
                    staff_ids,
                    "admin",
                    push_service.build_push_payload(
                        title=title,
                        body=body,
                        url=admin_path,
                        tag=f"implesia-ds-{event_type}-{event_id[:8]}",
                        scope="admin",
                        can_quick_reply=False,
                    ),
                )

    # 3. Staff Realtime Event (rt:staff:dropshipping)
    with contextlib.suppress(Exception):
        await realtime_hub.publish(
            STAFF_DROPSHIPPING_CHANNEL,
            "dropshipping.alert",
            {
                "event_id": event_id,
                "event_type": event_type,
                "title": title,
                "body": body,
                "url": admin_path,
                "entity_id": entity_id,
                "created_at": datetime.now(UTC).isoformat(),
            },
        )


async def publish_admin_dropshipping_badges(db: AsyncSession) -> dict[str, int]:
    """Recompute and broadcast current pending dropshipping sidebar counts to staff."""
    badges = await get_admin_dropshipping_badges(db)
    with contextlib.suppress(Exception):
        await realtime_hub.publish(
            STAFF_DROPSHIPPING_CHANNEL,
            "dropshipping.badges",
            badges,
        )
    return badges


# ---------------------------------------------------------------------------
# Task 2: Admin Sidebar Badge Counts for Pending Dropshipping Queues
# ---------------------------------------------------------------------------


async def get_admin_dropshipping_badges(db: AsyncSession) -> dict[str, int]:
    """Return pending counts for all dropshipping admin sidebar queues."""
    pending_applications = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(DropshipperProfile)
                .where(DropshipperProfile.status == DropshipperStatus.PENDING.value)
            )
        )
        or 0
    )
    pending_payouts = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(DropshipperPayoutRequest)
                .where(DropshipperPayoutRequest.status == PayoutRequestStatus.PENDING.value)
            )
        )
        or 0
    )
    pending_topups = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(DropshipperTopupRequest)
                .where(DropshipperTopupRequest.status == TopupRequestStatus.PENDING.value)
            )
        )
        or 0
    )
    pending_plan_payments = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(DropshipperPlanPaymentRequest)
                .where(DropshipperPlanPaymentRequest.status == PlanPaymentStatus.PENDING.value)
            )
        )
        or 0
    )
    pending_account_changes = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(DropshipperProfile)
                .where(DropshipperProfile.payout_account_change_pending.is_(True))
            )
        )
        or 0
    )
    awaiting_partner_orders = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(Order)
                .where(
                    Order.dropshipper_id.is_not(None),
                    Order.partner_fulfillment_status == "pending_partner",
                )
            )
        )
        or 0
    )
    total = (
        pending_applications
        + pending_payouts
        + pending_topups
        + pending_plan_payments
        + pending_account_changes
        + awaiting_partner_orders
    )
    return {
        "pending_applications": pending_applications,
        "pending_payouts": pending_payouts,
        "pending_topups": pending_topups,
        "pending_plan_payments": pending_plan_payments,
        "pending_account_changes": pending_account_changes,
        "awaiting_partner_orders": awaiting_partner_orders,
        "total": total,
    }


# ---------------------------------------------------------------------------
# Task 3: Partner Notifications (in-app + realtime + web push + money email)
# ---------------------------------------------------------------------------


async def notify_partner_event(
    db: AsyncSession,
    *,
    profile: DropshipperProfile | None,
    user_id: uuid.UUID,
    category: NotificationCategory,
    title: str,
    message: str,
    title_bn: str,
    message_bn: str,
    notif_type: str,
    url: str,
    order_id: uuid.UUID | None = None,
    order_number: str | None = None,
    is_money_event: bool = False,
    commit: bool = False,
    background: BackgroundTasks | None = None,
) -> bool:
    """Send a partner notification respecting per-category channel preferences.

    Money and security alerts are always delivered regardless of stored prefs.
    Returns True if at least one channel dispatched.
    """
    prefs = resolve_partner_preferences(profile.notification_preferences if profile else None)
    cat_prefs = prefs[category]
    allow_in_app = cat_prefs["in_app"] or category in LOCKED_CATEGORIES
    allow_push = cat_prefs["push"] or category in LOCKED_CATEGORIES
    allow_email = is_money_event and (cat_prefs["email"] or category == "money_payouts")

    dispatched = False
    if allow_in_app:
        await notification_service.create_dropshipper_notification(
            db,
            user_id,
            title=title,
            message=message,
            title_bn=title_bn,
            message_bn=message_bn,
            notif_type=notif_type,
            order_id=order_id,
            order_number=order_number,
            url=url,
            commit=commit,
            send_push=allow_push,
        )
        dispatched = True
    elif allow_push and push_service.is_configured():
        lang = await notification_service.resolve_user_language(db, user_id, fallback="bn")
        chosen_title = title_bn if lang == "bn" else title
        chosen_message = message_bn if lang == "bn" else message
        with contextlib.suppress(Exception):
            push_service.schedule_push_to_users(
                background,
                [user_id],
                "customer",
                push_service.build_push_payload(
                    title=chosen_title[:160],
                    body=chosen_message[:300],
                    url=url,
                    tag=f"implesia-dropship-{notif_type}-{order_id or user_id}",
                    scope="customer",
                    can_quick_reply=False,
                    action_url=url,
                ),
            )
            dispatched = True

    if allow_email and settings.smtp_host.strip():
        user_row = await db.execute(
            select(User.email, User.preferred_language).where(User.id == user_id)
        )
        row = user_row.first()
        if row and row[0]:
            lang = notification_service.known_language(row[1], fallback="bn")
            subj = title_bn if lang == "bn" else title
            body_text = message_bn if lang == "bn" else message
            _schedule_partner_money_email(
                background,
                to_email=str(row[0]),
                subject=subj,
                text=body_text,
                language=lang,
            )
            dispatched = True

    return dispatched


_ORDER_STATUS_COPY: dict[str, tuple[str, str, str, str]] = {
    "confirmed": (
        "Order #{number} confirmed",
        "Implesia confirmed order #{number} ({customer}) and queued it for packing.",
        "অর্ডার #{number} কনফার্ম হয়েছে",
        "ইমপ্লেসিয়া অর্ডার #{number} ({customer}) কনফার্ম করেছে এবং প্যাকিংয়ের জন্য প্রস্তুত হচ্ছে।",
    ),
    "packed": (
        "Order #{number} packed",
        "Order #{number} ({customer}) has been packed at Implesia Warehouse.",
        "অর্ডার #{number} প্যাক করা হয়েছে",
        "অর্ডার #{number} ({customer}) ইমপ্লেসিয়া ওয়্যারহাউসে প্যাক করা হয়েছে।",
    ),
    "shipped": (
        "Order #{number} shipped",
        "Order #{number} ({customer}) has been handed over to courier.",
        "অর্ডার #{number} শিপ করা হয়েছে",
        "অর্ডার #{number} ({customer}) কুরিয়ারে হস্তান্তর করা হয়েছে।",
    ),
    "delivered": (
        "Order #{number} delivered",
        "Order #{number} ({customer}) was delivered successfully.",
        "অর্ডার #{number} ডেলিভারি সম্পন্ন হয়েছে",
        "অর্ডার #{number} ({customer}) সফলভাবে ডেলিভারি হয়েছে।",
    ),
    "returned": (
        "Order #{number} returned (RTO)",
        "Order #{number} ({customer}) was returned by the customer/courier.",
        "অর্ডার #{number} রিটার্ন (RTO) হয়েছে",
        "অর্ডার #{number} ({customer}) রিটার্ন (RTO) হয়েছে।",
    ),
    "cancelled": (
        "Order #{number} cancelled",
        "Order #{number} ({customer}) has been cancelled.",
        "অর্ডার #{number} বাতিল হয়েছে",
        "অর্ডার #{number} ({customer}) বাতিল করা হয়েছে।",
    ),
}


async def notify_partner_order_status(
    db: AsyncSession,
    order: Order,
    new_status: str,
    *,
    commit: bool = False,
    background: BackgroundTasks | None = None,
) -> bool:
    """Notify the owning partner when a dropship order changes lifecycle status."""
    if order.dropshipper_id is None:
        return False
    key = new_status.strip().lower()
    if key not in _ORDER_STATUS_COPY:
        return False
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == order.dropshipper_id)
    )
    if profile is None:
        return False
    t_en, m_en, t_bn, m_bn = _ORDER_STATUS_COPY[key]
    return await notify_partner_event(
        db,
        profile=profile,
        user_id=profile.user_id,
        category="order_updates",
        title=t_en.format(number=order.number),
        message=m_en.format(number=order.number, customer=order.customer_name),
        title_bn=t_bn.format(number=order.number),
        message_bn=m_bn.format(number=order.number, customer=order.customer_name),
        notif_type="dropshipper_order_status",
        url=f"/dropshipper/orders?order={order.number}",
        order_id=order.id,
        order_number=order.number,
        commit=commit,
        background=background,
    )


async def maybe_notify_wallet_below_limit(
    db: AsyncSession,
    *,
    profile: DropshipperProfile,
    max_negative_limit: int,
    background: BackgroundTasks | None = None,
) -> bool:
    """Notify partner (money alert + email) if available wallet drops below negative limit."""
    if profile.available_balance >= -int(max_negative_limit):
        return False
    return await notify_partner_event(
        db,
        profile=profile,
        user_id=profile.user_id,
        category="money_payouts",
        title="Wallet below allowed limit — top up required",
        message=(
            f"Your wallet balance (৳{profile.available_balance}) is below the allowed "
            f"limit (-৳{max_negative_limit}). New orders to Implesia are paused until you top up."
        ),
        title_bn="ওয়ালেট ব্যালেন্স সীমার নিচে — টপ-আপ প্রয়োজন",
        message_bn=(
            f"আপনার ওয়ালেট ব্যালেন্স (৳{profile.available_balance}) অনুমোদিত সীমার "
            f"(-৳{max_negative_limit}) নিচে নেমে গেছে। টপ-আপ না করা পর্যন্ত নতুন অর্ডার পাঠানো বন্ধ থাকবে।"
        ),
        notif_type="dropshipper_wallet_limit",
        url="/dropshipper/wallet",
        is_money_event=True,
        commit=False,
        background=background,
    )


async def maybe_alert_admin_partner_rto(
    db: AsyncSession,
    *,
    profile: DropshipperProfile,
    background: BackgroundTasks | None = None,
) -> bool:
    """Alert admins when a partner's RTO rate crosses the configured threshold (24h cooldown)."""
    resolved = int(profile.delivered_count) + int(profile.returned_count)
    if resolved < settings.partner_rto_alert_min_orders:
        return False
    rto_pct = round((int(profile.returned_count) / resolved) * 100)
    if rto_pct < settings.partner_rto_alert_threshold_pct:
        return False

    now = datetime.now(UTC)
    if profile.rto_alert_last_sent_at is not None:
        last = profile.rto_alert_last_sent_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        if now - last < _RTO_ALERT_COOLDOWN:
            return False

    profile.rto_alert_last_sent_at = now
    await notify_admin_dropship_event(
        db,
        event_type="partner_rto_high",
        title=f"High Partner RTO Alert: {profile.shop_name} ({rto_pct}%)",
        body=(
            f"{profile.shop_name} has {profile.returned_count} returned out of "
            f"{resolved} resolved orders ({rto_pct}% RTO, "
            f"threshold {settings.partner_rto_alert_threshold_pct}%)."
        ),
        telegram_lines=[
            f"Shop: {profile.shop_name} ({profile.shop_phone})",
            f"RTO Rate: {rto_pct}% ({profile.returned_count}/{resolved} resolved orders)",
            f"Threshold: {settings.partner_rto_alert_threshold_pct}%",
        ],
        admin_path=f"/admin/dropshipping/partners/{profile.id}",
        entity_id=str(profile.id),
        background=background,
    )
    return True
