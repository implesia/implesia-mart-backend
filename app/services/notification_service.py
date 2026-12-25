import contextlib
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import CustomerNotification
from app.models.order import Order
from app.models.user import User
from app.schemas.customer import normalize_bd_phone
from app.services.realtime_hub import realtime_hub, user_channel

RETENTION_DAYS = 30
_PURGE_INTERVAL_SECONDS = 3600.0
_last_purge_at: float | None = None

TEMPLATES: dict[str, dict[str, dict[str, str]]] = {
    "bn": {
        "new": {
            "title": "অর্ডার গৃহীত হয়েছে",
            "message": "আপনার অর্ডার #{number} সফলভাবে সিস্টেমে যুক্ত হয়েছে। শীঘ্রই ভেরিফিকেশন করা হবে।",
        },
        "confirmed": {
            "title": "অর্ডার কনফার্ম হয়েছে",
            "message": "আপনার অর্ডার #{number} সফলভাবে কনফার্ম করা হয়েছে। শীঘ্রই পার্সেল প্রস্তুত করা হবে।",
        },
        "packed": {
            "title": "অর্ডার প্যাকেজিং সম্পন্ন",
            "message": "আপনার অর্ডার #{number} এর প্যাকেজিং সম্পন্ন হয়েছে এবং কুরিয়ারে হস্তান্তরের অপেক্ষায় আছে।",
        },
        "shipped": {
            "title": "অর্ডার ডেলিভারির পথে",
            "message": (
                "আপনার অর্ডার #{number} কুরিয়ারে হস্তান্তর করা হয়েছে। কুরিয়ার: {courier} (ট্র্যাকিং: {tracking})।"
            ),
        },
        "delivered": {
            "title": "অর্ডার সফলভাবে পৌঁছেছে",
            "message": (
                "আপনার অর্ডার #{number} সফলভাবে ডেলিভারি সম্পন্ন হয়েছে। "
                "Implesia Mart-এর সাথে থাকার জন্য ধন্যবাদ!"
            ),
        },
        "cancelled": {
            "title": "অর্ডার বাতিল হয়েছে",
            "message": (
                "আপনার অর্ডার #{number} বাতিল করা হয়েছে। কোনো জিজ্ঞাসা থাকলে আমাদের সাপোর্টে যোগাযোগ করুন।"
            ),
        },
        "returned": {
            "title": "অর্ডার রিটার্ন সম্পন্ন",
            "message": "আপনার অর্ডার #{number} রিটার্ন হিসেবে প্রসেস করা হয়েছে।",
        },
    },
    "en": {
        "new": {
            "title": "Order Placed",
            "message": "Your order #{number} has been placed and is waiting for review.",
        },
        "confirmed": {
            "title": "Order Confirmed",
            "message": "Your order #{number} is confirmed and will be packed shortly.",
        },
        "packed": {
            "title": "Order Packed",
            "message": "Your order #{number} has been packed and ready for dispatch.",
        },
        "shipped": {
            "title": "Order Shipped",
            "message": "Your order #{number} is on the way via {courier} (Tracking: {tracking}).",
        },
        "delivered": {
            "title": "Order Delivered",
            "message": (
                "Your order #{number} has been delivered. "
                "Thank you for shopping with Implesia Mart!"
            ),
        },
        "cancelled": {
            "title": "Order Cancelled",
            "message": (
                "Your order #{number} was cancelled. Please contact support if you need help."
            ),
        },
        "returned": {
            "title": "Order Returned",
            "message": "Your order #{number} has been returned.",
        },
    },
}


def clip_action_url(value: str | None) -> str | None:
    """Return a stored deep-link path/URL, capped at the column length."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return text[:500]


def notification_created_payload(
    notification: CustomerNotification,
    *,
    unread_count: int,
    order_number: str | None = None,
) -> dict[str, Any]:
    """Shared `notification.created` envelope for WebSocket fan-out."""
    created_iso = (
        notification.created_at.isoformat()
        if notification.created_at is not None
        else datetime.now(UTC).isoformat()
    )
    payload: dict[str, Any] = {
        "id": str(notification.id),
        "order_id": str(notification.order_id) if notification.order_id else None,
        "type": notification.type,
        "title": notification.title,
        "message": notification.message,
        "is_read": notification.is_read,
        "language": notification.language,
        "action_url": notification.action_url,
        "created_at": created_iso,
        "unread_count": unread_count,
        "order_number": order_number,
    }
    return payload


def known_language(value: str | None, *, fallback: str = "bn") -> str:
    """Return ``bn`` or ``en``. Anything else becomes ``fallback`` (itself ``bn`` or ``en``)."""
    if isinstance(value, str) and value.lower() in ("bn", "en"):
        return value.lower()
    if fallback.lower() in ("bn", "en"):
        return fallback.lower()
    return "bn"


async def resolve_user_language(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    fallback: str = "bn",
) -> str:
    """Portal language for a user. Null or unknown stored values use ``fallback`` (Bangla)."""
    stored = await db.scalar(select(User.preferred_language).where(User.id == user_id))
    return known_language(stored if isinstance(stored, str) else None, fallback=fallback)


async def create_order_status_notification(
    db: AsyncSession,
    order: Order,
    new_status: str,
    language: str | None = None,
) -> CustomerNotification | None:
    # White-label guard: dropship orders belong to the partner's brand, never an
    # Implesia Mart customer account (even if the customer's phone matches one).
    if order.dropshipper_id is not None:
        return None

    user_id = order.user_id
    if user_id is None and order.phone:
        lookup_phone = order.phone
        with contextlib.suppress(ValueError):
            lookup_phone = normalize_bd_phone(order.phone)
        matched = await db.scalar(select(User.id).where(User.phone == lookup_phone))
        if matched:
            user_id = matched

    if user_id is None:
        return None

    if language is not None:
        lang = known_language(language, fallback="bn")
    else:
        lang = await resolve_user_language(db, user_id, fallback="bn")
    status_key = new_status.lower()
    tmpl = TEMPLATES.get(lang, TEMPLATES["bn"]).get(
        status_key,
        {
            "title": f"অর্ডার স্ট্যাটাস: {new_status}" if lang == "bn" else f"Order Status: {new_status}",
            "message": f"আপনার অর্ডার #{order.number} এর স্ট্যাটাস পরিবর্তিত হয়ে {new_status} হয়েছে।"
            if lang == "bn"
            else f"Your order #{order.number} status has been updated to {new_status}.",
        },
    )

    courier_clean = (order.courier_name or "").strip()
    tracking_clean = (order.tracking_number or "").strip()

    title = tmpl["title"].format(number=order.number)
    if status_key == "shipped":
        if lang == "bn":
            if courier_clean and tracking_clean:
                message = (
                    f"আপনার অর্ডার #{order.number} {courier_clean}-এর মাধ্যমে ডেলিভারির পথে রয়েছে "
                    f"(ট্র্যাকিং: {tracking_clean})।"
                )
            elif courier_clean:
                message = (
                    f"আপনার অর্ডার #{order.number} {courier_clean}-এর মাধ্যমে ডেলিভারির পথে রয়েছে।"
                )
            elif tracking_clean:
                message = (
                    f"আপনার অর্ডার #{order.number} কুরিয়ারে হস্তান্তর করা হয়েছে "
                    f"(ট্র্যাকিং: {tracking_clean})।"
                )
            else:
                message = (
                    f"আপনার অর্ডার #{order.number} কুরিয়ারে হস্তান্তর করা হয়েছে "
                    "এবং শীঘ্রই ডেলিভারি করা হবে।"
                )
        else:
            if courier_clean and tracking_clean:
                message = (
                    f"Your order #{order.number} is on the way via {courier_clean} "
                    f"(Tracking: {tracking_clean})."
                )
            elif courier_clean:
                message = f"Your order #{order.number} is on the way via {courier_clean}."
            elif tracking_clean:
                message = (
                    f"Your order #{order.number} has been handed over to the courier "
                    f"(Tracking: {tracking_clean})."
                )
            else:
                message = (
                    f"Your order #{order.number} has been handed over to the courier "
                    "and is on its way."
                )
    else:
        message = tmpl["message"].format(
            number=order.number,
            courier=courier_clean,
            tracking=tracking_clean,
        )

    action_url = clip_action_url(f"/dashboard/orders?order={order.number}")
    notification = CustomerNotification(
        user_id=user_id,
        order_id=order.id,
        type="order_status",
        title=title[:160],
        message=message[:1000],
        language=lang,
        is_read=False,
        action_url=action_url,
    )
    db.add(notification)
    await db.commit()
    await db.refresh(notification)
    await maybe_purge_expired_notifications(db)
    unread_count = await count_unread_notifications(db, user_id)
    channel = user_channel(user_id)
    await realtime_hub.publish(
        channel,
        "notification.created",
        notification_created_payload(
            notification, unread_count=unread_count, order_number=order.number
        ),
    )
    await realtime_hub.publish(
        channel,
        "notification.unread",
        {"unread_count": unread_count},
    )
    from app.services import push_service

    if push_service.is_configured():
        push_service.schedule_push_to_users(
            None,
            [user_id],
            "customer",
            push_service.build_push_payload(
                title=notification.title,
                body=notification.message,
                url=action_url or f"/dashboard/orders?order={order.number}",
                tag=f"implesia-order-{order.id}",
                scope="customer",
                can_quick_reply=False,
                action_url=notification.action_url,
            ),
        )
    return notification


async def create_dropshipper_notification(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    title: str,
    message: str,
    title_bn: str | None = None,
    message_bn: str | None = None,
    notif_type: str = "dropshipper_wallet",
    order_id: uuid.UUID | None = None,
    order_number: str | None = None,
    url: str = "/dropshipper/wallet",
    action_url: str | None = None,
    commit: bool = False,
    send_push: bool = True,
) -> CustomerNotification:
    """Create a live notification + WS + Web Push for a dropshipper partner."""
    lang = await resolve_user_language(db, user_id, fallback="bn")
    chosen_title = title_bn if lang == "bn" and title_bn else title
    chosen_message = message_bn if lang == "bn" and message_bn else message
    stored_action_url = clip_action_url(action_url if action_url is not None else url)
    notification = CustomerNotification(
        user_id=user_id,
        order_id=order_id,
        type=notif_type[:40],
        title=chosen_title[:160],
        message=chosen_message[:1000],
        language=lang,
        is_read=False,
        action_url=stored_action_url,
    )
    db.add(notification)
    if commit:
        await db.commit()
        await db.refresh(notification)
    else:
        await db.flush()
    unread_count = await count_unread_notifications(db, user_id)
    channel = user_channel(user_id)
    with contextlib.suppress(Exception):
        await realtime_hub.publish(
            channel,
            "notification.created",
            notification_created_payload(
                notification, unread_count=unread_count, order_number=order_number
            ),
        )
        await realtime_hub.publish(
            channel,
            "notification.unread",
            {"unread_count": unread_count},
        )
    from app.services import push_service

    if send_push and push_service.is_configured():
        with contextlib.suppress(Exception):
            push_service.schedule_push_to_users(
                None,
                [user_id],
                "customer",
                push_service.build_push_payload(
                    title=notification.title,
                    body=notification.message,
                    url=stored_action_url or url,
                    tag=f"implesia-dropship-{notification.id}",
                    scope="customer",
                    can_quick_reply=False,
                    action_url=notification.action_url,
                ),
            )
    return notification


def _retention_cutoff() -> datetime:
    return datetime.now(UTC) - timedelta(days=RETENTION_DAYS)


async def purge_expired_notifications(db: AsyncSession) -> int:
    """Physically delete notifications older than 30 days from customer_notifications."""
    global _last_purge_at
    cutoff = _retention_cutoff()
    stmt = (
        delete(CustomerNotification)
        .where(CustomerNotification.created_at < cutoff)
        .execution_options(synchronize_session=False)
    )
    result = await db.execute(stmt)
    await db.commit()
    _last_purge_at = time.monotonic()
    return int(getattr(result, "rowcount", 0) or 0)


async def maybe_purge_expired_notifications(
    db: AsyncSession,
    *,
    force: bool = False,
) -> int:
    """Throttled global cleanup so expired notifications are automatically removed."""
    now = time.monotonic()
    if force or _last_purge_at is None or (now - _last_purge_at) >= _PURGE_INTERVAL_SECONDS:
        return await purge_expired_notifications(db)
    return 0


async def _purge_user_expired_notifications(
    db: AsyncSession,
    user_id: uuid.UUID,
    cutoff: datetime,
) -> int:
    stmt = (
        delete(CustomerNotification)
        .where(
            CustomerNotification.user_id == user_id,
            CustomerNotification.created_at < cutoff,
        )
        .execution_options(synchronize_session=False)
    )
    result = await db.execute(stmt)
    deleted = int(getattr(result, "rowcount", 0) or 0)
    if deleted > 0:
        await db.commit()
    return deleted


async def count_unread_notifications(db: AsyncSession, user_id: uuid.UUID) -> int:
    cutoff = _retention_cutoff()
    unread_stmt = select(func.count(CustomerNotification.id)).where(
        CustomerNotification.user_id == user_id,
        CustomerNotification.is_read.is_(False),
        CustomerNotification.created_at >= cutoff,
    )
    return int((await db.scalar(unread_stmt)) or 0)


async def get_user_notifications(
    db: AsyncSession,
    user_id: uuid.UUID,
    limit: int = 50,
) -> tuple[list[CustomerNotification], int]:
    cutoff = _retention_cutoff()
    now = time.monotonic()
    if _last_purge_at is None or (now - _last_purge_at) >= _PURGE_INTERVAL_SECONDS:
        await purge_expired_notifications(db)
    else:
        await _purge_user_expired_notifications(db, user_id, cutoff)

    stmt = (
        select(CustomerNotification)
        .where(
            CustomerNotification.user_id == user_id,
            CustomerNotification.created_at >= cutoff,
        )
        .order_by(CustomerNotification.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    notifications = list(result.scalars().all())

    unread_count = await count_unread_notifications(db, user_id)
    return notifications, unread_count


async def get_notification_detail(
    db: AsyncSession,
    notification_id: uuid.UUID,
    user_id: uuid.UUID,
) -> tuple[CustomerNotification, Order | None] | None:
    cutoff = _retention_cutoff()
    stmt = (
        select(CustomerNotification, Order)
        .outerjoin(Order, Order.id == CustomerNotification.order_id)
        .where(
            CustomerNotification.id == notification_id,
            CustomerNotification.user_id == user_id,
            CustomerNotification.created_at >= cutoff,
        )
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    return row[0], row[1]


async def set_read_state(
    db: AsyncSession,
    notification_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    is_read: bool,
) -> CustomerNotification | None:
    notif = await db.scalar(
        select(CustomerNotification).where(
            CustomerNotification.id == notification_id,
            CustomerNotification.user_id == user_id,
        )
    )
    if notif is None:
        return None
    notif.is_read = is_read
    await db.commit()
    await db.refresh(notif)
    unread_count = await count_unread_notifications(db, user_id)
    await realtime_hub.publish(
        user_channel(user_id),
        "notification.unread",
        {"unread_count": unread_count},
    )
    return notif


async def admin_delete_notification(
    db: AsyncSession,
    notification_id: uuid.UUID,
) -> bool:
    stmt = delete(CustomerNotification).where(CustomerNotification.id == notification_id)
    res = await db.execute(stmt)
    await db.commit()
    count = getattr(res, "rowcount", 0) or 0
    return bool(count > 0)


async def mark_read(
    db: AsyncSession,
    notification_id: uuid.UUID,
    user_id: uuid.UUID,
) -> bool:
    return (await set_read_state(db, notification_id, user_id, is_read=True)) is not None


async def mark_unread(
    db: AsyncSession,
    notification_id: uuid.UUID,
    user_id: uuid.UUID,
) -> bool:
    return (await set_read_state(db, notification_id, user_id, is_read=False)) is not None


async def mark_all_read(db: AsyncSession, user_id: uuid.UUID) -> int:
    stmt = (
        update(CustomerNotification)
        .where(
            CustomerNotification.user_id == user_id,
            CustomerNotification.is_read.is_(False),
        )
        .values(is_read=True)
    )
    res = await db.execute(stmt)
    await db.commit()
    updated_count = int(getattr(res, "rowcount", 0) or 0)
    unread_count = await count_unread_notifications(db, user_id)
    await realtime_hub.publish(
        user_channel(user_id),
        "notification.unread",
        {"unread_count": unread_count},
    )
    return updated_count
