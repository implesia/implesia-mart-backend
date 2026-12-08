"""Shared dropship order routing guards, single-alert claim, and partner notifications.

Enforces the unified order-routing rules for storefront auto-forward, manual
partner confirmation, partner offline orders, and admin overrides:
- One shared guard function (`evaluate_forward_guards` / `require_forward_guards`)
  checking program enabled, approved profile, negative wallet limit, new-seller
  active-order cap, stock availability, and future plan holds.
- One atomic Implesia alert claim (`claim_implesia_order_alert` via
  ``orders.implesia_alerted_at IS NULL``) so every order sends at most ONE
  Telegram message, ONE staff Web Push, and ONE staff realtime event.
- Localized partner notifications (in-app + realtime + web push) in the
  partner's preferred language (`bn` default, or `en`).
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTasks

from app.core.exceptions import ConflictError, PermissionDeniedError, UnprocessableError
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.order import ActivityAction, Order, OrderActivity, OrderStatus
from app.models.product import Product, ProductVariant
from app.services import (
    dropshipping_service,
    notification_service,
    push_service,
    telegram_notify,
)
from app.services.realtime_hub import STAFF_ORDERS_CHANNEL, realtime_hub

ForwardSource = Literal["auto", "partner", "admin", "offline"]

_ACTIVE_FORWARDED_STATUSES = (
    OrderStatus.NEW.value,
    OrderStatus.CONFIRMED.value,
    OrderStatus.PACKED.value,
    OrderStatus.SHIPPED.value,
)

_SOURCE_LABELS: dict[str, str] = {
    "auto": "auto-forwarded",
    "partner": "partner-confirmed",
    "admin": "admin-forwarded",
    "offline": "partner-offline",
}


@dataclass(frozen=True)
class StockCheckItem:
    product_id: uuid.UUID | None
    variant_id: uuid.UUID | None
    quantity: int
    title: str


@dataclass(frozen=True)
class ForwardGuardResult:
    ok: bool
    code: str | None = None
    reason_en: str = ""
    reason_bn: str = ""
    http_status: int = 422


async def get_admin_review_states(
    db: AsyncSession,
    order_ids: list[uuid.UUID],
) -> dict[uuid.UUID, tuple[bool, bool]]:
    """Return ``{order_id: (has_hold, has_approval)}`` deterministically (order-independent).

    An order is held for admin pricing review iff ``has_hold and not has_approval``.
    Completely immune to identical ``created_at`` timestamps or random UUID ordering.
    """
    if not order_ids:
        return {}
    rows = (
        await db.execute(
            select(OrderActivity.order_id, OrderActivity.detail).where(
                OrderActivity.order_id.in_(order_ids),
                OrderActivity.action == ActivityAction.NOTE_CHANGED.value,
            )
        )
    ).all()
    held_set: set[uuid.UUID] = set()
    approved_set: set[uuid.UUID] = set()
    for oid, detail in rows:
        if not isinstance(detail, dict):
            continue
        if detail.get("needs_admin_review") is True:
            held_set.add(oid)
        if detail.get("admin_review_approved") is True:
            approved_set.add(oid)
    return {oid: (oid in held_set, oid in approved_set) for oid in order_ids}


async def get_orders_held_for_admin_review(
    db: AsyncSession,
    order_ids: list[uuid.UUID],
) -> set[uuid.UUID]:
    """Return the subset of order_ids currently held for admin pricing review."""
    states = await get_admin_review_states(db, order_ids)
    return {
        oid for oid, (has_hold, has_approval) in states.items() if has_hold and not has_approval
    }


async def is_order_held_for_admin_review(
    db: AsyncSession,
    order_id: uuid.UUID,
) -> bool:
    """Return True if this order is currently held awaiting admin pricing review."""
    return order_id in await get_orders_held_for_admin_review(db, [order_id])


async def count_active_forwarded_orders(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    *,
    exclude_order_id: uuid.UUID | None = None,
) -> int:
    """Count active dropship orders already routed to Implesia for a partner."""
    conds = [
        Order.dropshipper_id == dropshipper_id,
        Order.status.in_(_ACTIVE_FORWARDED_STATUSES),
        or_(
            Order.fulfillment_owner.is_(None),
            Order.fulfillment_owner == "implesia",
        ),
        or_(
            Order.partner_fulfillment_status.is_(None),
            Order.partner_fulfillment_status == "sent_to_implesia",
        ),
    ]
    if exclude_order_id is not None:
        conds.append(Order.id != exclude_order_id)
    count = await db.scalar(select(func.count(Order.id)).where(*conds))
    return int(count or 0)


async def evaluate_forward_guards(
    db: AsyncSession,
    *,
    profile: DropshipperProfile | None,
    order: Order | None = None,
    items: list[StockCheckItem] | None = None,
    exclude_order_id: uuid.UUID | None = None,
) -> ForwardGuardResult:
    """Shared guard function for both auto-forward and manual Confirm & Send."""
    settings_row = await dropshipping_service.get_settings_row(db)
    if not settings_row.enabled:
        return ForwardGuardResult(
            ok=False,
            code="dropshipping_paused",
            reason_en="Dropshipping program is currently disabled.",
            reason_bn="ড্রপশিপিং প্রোগ্রাম সাময়িকভাবে বন্ধ আছে।",
            http_status=403,
        )

    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        return ForwardGuardResult(
            ok=False,
            code="partner_not_approved",
            reason_en="Only approved dropshippers can forward orders to Implesia.",
            reason_bn="শুধু অনুমোদিত পার্টনাররা ইমপ্লেসিয়ায় অর্ডার পাঠাতে পারবেন।",
            http_status=403,
        )

    if (
        order is not None
        and order.partner_fulfillment_status == "pending_partner"
        and await is_order_held_for_admin_review(db, order.id)
    ):
        return ForwardGuardResult(
            ok=False,
            code="admin_review_pending",
            reason_en=(
                "This order is held pending admin pricing review and cannot be forwarded "
                "until an admin approves it."
            ),
            reason_bn=(
                "এই অর্ডারটি অ্যাডমিন প্রাইসিং রিভিউ-এর জন্য আটকে আছে; "
                "অ্যাডমিন অনুমোদন না করা পর্যন্ত ফরওয়ার্ড করা যাবে না।"
            ),
            http_status=409,
        )

    from app.services import dropship_expiry_service

    on_hold, _ = await dropship_expiry_service.is_partner_on_order_hold(db, profile.user_id)
    if on_hold:
        return ForwardGuardResult(
            ok=False,
            code="partner_orders_on_hold",
            reason_en=(
                "New order forwarding is paused because your subscription expired past the grace "
                "period. Renew your plan on Billing to resume."
            ),
            reason_bn=(
                "আপনার সাবস্ক্রিপশনের গ্রেস পিরিয়ড শেষ হওয়ায় নতুন অর্ডার ফরওয়ার্ড সাময়িকভাবে "
                "স্থগিত আছে। পুনরায় চালু করতে বিলিং পেজ থেকে প্ল্যান রিনিউ করুন।"
            ),
            http_status=403,
        )

    # 1. Negative wallet limit check
    if profile.available_balance < settings_row.negative_wallet_limit:
        return ForwardGuardResult(
            ok=False,
            code="wallet_limit_exceeded",
            reason_en=(
                f"Wallet balance (৳{profile.available_balance}) is below the allowed limit "
                f"(৳{settings_row.negative_wallet_limit}). "
                "Please clear dues via Wallet Top-Up first."
            ),
            reason_bn=(
                f"আপনার ওয়ালেট ব্যালেন্স (৳{profile.available_balance}) নির্ধারিত সীমার "
                f"(৳{settings_row.negative_wallet_limit}) নিচে আছে। অনুগ্রহ করে আগে ওয়ালেট টপ-আপ করুন।"
            ),
            http_status=422,
        )

    # 2. New-seller active-order cap check
    if profile.tier == DropshipperTier.NEW.value:
        excl = exclude_order_id or (order.id if order is not None else None)
        active_sent = await count_active_forwarded_orders(
            db, profile.user_id, exclude_order_id=excl
        )
        if active_sent >= settings_row.new_seller_max_active_orders:
            return ForwardGuardResult(
                ok=False,
                code="active_order_limit_reached",
                reason_en=(
                    f"New seller limit reached ({settings_row.new_seller_max_active_orders} "
                    "active orders). Wait for existing orders to deliver before forwarding more."
                ),
                reason_bn=(
                    f"নতুন সেলারের সর্বোচ্চ সক্রিয় অর্ডার সীমা "
                    f"({settings_row.new_seller_max_active_orders}টি) পূর্ণ হয়েছে। "
                    "আগের অর্ডার ডেলিভারি হওয়ার পর আবার পাঠান।"
                ),
                http_status=422,
            )

    # 3. Stock availability check (when inventory is not already held on the order)
    check_list: list[StockCheckItem] = []
    if items is not None:
        check_list = items
    elif order is not None and not order.inventory_held:
        check_list = [
            StockCheckItem(
                product_id=it.product_id,
                variant_id=it.variant_id,
                quantity=int(it.quantity),
                title=it.title,
            )
            for it in order.items
        ]

    for item in check_list:
        if item.variant_id is not None:
            variant = await db.get(ProductVariant, item.variant_id)
            if variant is None or (
                variant.quantity is not None and variant.quantity < item.quantity
            ):
                return ForwardGuardResult(
                    ok=False,
                    code="insufficient_stock",
                    reason_en=f"Insufficient stock for {item.title}.",
                    reason_bn=f"{item.title} পণ্যের পর্যাপ্ত স্টক নেই।",
                    http_status=422,
                )
        elif item.product_id is not None:
            prod = await db.get(Product, item.product_id)
            if prod is None or (prod.quantity is not None and prod.quantity < item.quantity):
                return ForwardGuardResult(
                    ok=False,
                    code="insufficient_stock",
                    reason_en=f"Insufficient stock for {item.title}.",
                    reason_bn=f"{item.title} পণ্যের পর্যাপ্ত স্টক নেই।",
                    http_status=422,
                )

    # 4. Extension point for future subscription/plan hold checks
    return ForwardGuardResult(ok=True)


async def require_forward_guards(
    db: AsyncSession,
    *,
    profile: DropshipperProfile | None,
    order: Order | None = None,
    items: list[StockCheckItem] | None = None,
    exclude_order_id: uuid.UUID | None = None,
) -> None:
    """Enforce shared forwarding guards, raising AppError with stable error.code."""
    result = await evaluate_forward_guards(
        db,
        profile=profile,
        order=order,
        items=items,
        exclude_order_id=exclude_order_id,
    )
    if result.ok:
        return
    if result.http_status == 403:
        raise PermissionDeniedError(result.reason_en, code=result.code or "forbidden")
    if result.http_status == 409:
        raise ConflictError(result.reason_en, code=result.code or "conflict")
    raise UnprocessableError(result.reason_en, code=result.code or "unprocessable")


def routing_label_for(source: str | None) -> str:
    return _SOURCE_LABELS.get((source or "").strip().lower(), "partner-confirmed")


async def claim_implesia_order_alert(db: AsyncSession, order_id: uuid.UUID) -> bool:
    """Atomically claim the single Implesia alert for an order.

    Returns True only once per order across Telegram, Staff Web Push, and
    Staff Realtime events, preventing duplicates on retries or double clicks.
    """
    claimed = (
        await db.execute(
            update(Order)
            .where(Order.id == order_id, Order.implesia_alerted_at.is_(None))
            .values(implesia_alerted_at=datetime.now(UTC))
            .returning(Order.id)
        )
    ).first()
    await db.commit()
    return claimed is not None


async def notify_implesia_dropship_order(
    db: AsyncSession,
    background: BackgroundTasks | None,
    order: Order,
    *,
    source: ForwardSource,
) -> bool:
    """Fire the single Implesia alert (Telegram + staff Web Push + realtime).

    Idempotent via ``orders.implesia_alerted_at`` (plus ``telegram_notified_at``
    inside ``telegram_notify.notify_new_order``). Returns True if this call
    claimed and dispatched the alert.
    """
    if not await claim_implesia_order_alert(db, order.id):
        return False

    label = routing_label_for(source)
    shop_name = order.white_label_shop_name or "Dropship Partner"
    wholesale_part = (
        f" · Wholesale ৳{int(order.dropship_wholesale_total)}"
        if order.dropship_wholesale_total is not None
        else ""
    )

    # 1. Telegram (uses its own atomic telegram_notified_at claim too)
    if background is not None:
        await telegram_notify.notify_new_order(
            db,
            background,
            order,
            routing_label=label,
        )

    # 2. Staff Web Push
    if background is not None and push_service.is_configured():
        with contextlib.suppress(Exception):
            staff_ids = await push_service.staff_ids_with_module_read(db, "orders")
            if staff_ids:
                push_service.schedule_push_to_users(
                    background,
                    staff_ids,
                    "admin",
                    push_service.build_push_payload(
                        title=f"DROPSHIP Order #{order.number} ({label})",
                        body=(
                            f"{shop_name} · {order.customer_name} · "
                            f"COD ৳{int(order.total)}{wholesale_part}"
                        ),
                        url=f"/admin/orders/{order.id}",
                        tag=f"implesia-order-{order.id}",
                        scope="admin",
                        can_quick_reply=False,
                    ),
                )

    # 3. Staff Realtime Event
    with contextlib.suppress(Exception):
        await realtime_hub.publish(
            STAFF_ORDERS_CHANNEL,
            "order.new",
            {
                "id": str(order.id),
                "number": order.number,
                "status": order.status,
                "origin": order.origin,
                "channel": "dropship",
                "customer_name": order.customer_name,
                "total": int(order.total),
                "dropship_wholesale_total": order.dropship_wholesale_total,
                "white_label_shop_name": shop_name,
                "partner_fulfillment_status": order.partner_fulfillment_status,
                "forwarded_source": source,
                "routing_label": label,
                "payment_method": order.payment_method,
                "created_at": order.created_at.isoformat(),
            },
        )
    return True


async def notify_partner_auto_forwarded(
    db: AsyncSession,
    *,
    partner_user_id: uuid.UUID,
    order: Order,
) -> None:
    """Info notification when a storefront order was auto-forwarded to Implesia."""
    await notification_service.create_dropshipper_notification(
        db,
        partner_user_id,
        title=f"Order #{order.number} auto-forwarded to Implesia",
        message=(
            f"Storefront order #{order.number} from {order.customer_name} "
            f"(৳{int(order.total)}) was automatically forwarded to Implesia Warehouse."
        ),
        title_bn=f"অর্ডার #{order.number} স্বয়ংক্রিয়ভাবে ইমপ্লেসিয়ায় পাঠানো হয়েছে",
        message_bn=(
            f"{order.customer_name}-এর স্টোরফ্রন্ট অর্ডার #{order.number} "
            f"(৳{int(order.total)}) স্বয়ংক্রিয়ভাবে ইমপ্লেসিয়া ওয়্যারহাউসে পাঠানো হয়েছে।"
        ),
        notif_type="dropshipper_order",
        order_id=order.id,
        order_number=order.number,
        url=f"/dropshipper/orders?order={order.number}",
        commit=True,
    )


async def notify_partner_pending_confirm(
    db: AsyncSession,
    *,
    partner_user_id: uuid.UUID,
    order: Order,
    guard_failure: ForwardGuardResult | None = None,
) -> None:
    """Actionable alert for partner to confirm & send a pending storefront order."""
    deep_link = f"/dropshipper/orders?order={order.number}&action=confirm"
    if guard_failure is not None:
        await notification_service.create_dropshipper_notification(
            db,
            partner_user_id,
            title=f"Action needed: Order #{order.number} held (not auto-forwarded)",
            message=(
                f"Order #{order.number} (৳{int(order.total)}) could not be auto-forwarded: "
                f"{guard_failure.reason_en} Resolve this and click Confirm & Send to Implesia."
            ),
            title_bn=f"অর্ডার #{order.number} আটকে আছে — অটো-ফরওয়ার্ড হয়নি",
            message_bn=(
                f"অর্ডার #{order.number} (৳{int(order.total)}) অটো-ফরওয়ার্ড করা যায়নি: "
                f"{guard_failure.reason_bn} সমাধান করে Confirm & Send করুন।"
            ),
            notif_type="dropshipper_order_action",
            order_id=order.id,
            order_number=order.number,
            url=deep_link,
            commit=True,
        )
        return

    await notification_service.create_dropshipper_notification(
        db,
        partner_user_id,
        title=f"New storefront order #{order.number} — Confirm & Send",
        message=(
            f"New order #{order.number} from {order.customer_name} (৳{int(order.total)}) "
            "is waiting for your confirmation before sending to Implesia Warehouse."
        ),
        title_bn=f"নতুন স্টোরফ্রন্ট অর্ডার #{order.number} — কনফার্ম ও পাঠান",
        message_bn=(
            f"{order.customer_name}-এর নতুন অর্ডার #{order.number} (৳{int(order.total)}) "
            "অপেক্ষায় আছে। কাস্টমারের সাথে কথা বলে ইমপ্লেসিয়ায় পাঠান।"
        ),
        notif_type="dropshipper_order_action",
        order_id=order.id,
        order_number=order.number,
        url=deep_link,
        commit=True,
    )
