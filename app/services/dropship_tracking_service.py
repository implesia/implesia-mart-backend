"""Customer order-tracking service on partner storefront theme (Phase 8 / F3B)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.models.courier import CourierShipment
from app.models.dropshipper_store import DropshipperStore
from app.models.order import Order
from app.models.user import User
from app.services import dropship_subscription_service

DHAKA_TZ = ZoneInfo("Asia/Dhaka")

_STATUS_MAP: dict[str, tuple[str, str, str, int]] = {
    "new": ("placed", "অর্ডার গৃহীত হয়েছে", "Order Placed", 0),
    "pending": ("placed", "অর্ডার গৃহীত হয়েছে", "Order Placed", 0),
    "confirmed": ("confirmed", "অর্ডার কনফার্ম হয়েছে", "Confirmed", 1),
    "packed": ("packed", "প্যাকেজিং সম্পন্ন", "Packed", 2),
    "ready_to_pack": ("confirmed", "অর্ডার কনফার্ম হয়েছে", "Confirmed", 1),
    "shipped": ("handed_to_courier", "কুরিয়ারে হস্তান্তর করা হয়েছে", "Handed to Courier", 3),
    "in_transit": ("handed_to_courier", "কুরিয়ারে আছে", "In Transit", 3),
    "out_for_delivery": ("out_for_delivery", "ডেলিভারির পথে", "Out for Delivery", 4),
    "delivered": ("delivered", "ডেলিভারি সম্পন্ন", "Delivered", 5),
    "cancelled": ("cancelled", "অর্ডার বাতিল করা হয়েছে", "Cancelled", -1),
    "returned": ("returned", "অর্ডার রিটার্ন হয়েছে", "Returned", -1),
}

_TIMELINE_STEPS: list[tuple[str, str, str]] = [
    ("placed", "অর্ডার গৃহীত", "Order Placed"),
    ("confirmed", "কনফার্মড", "Confirmed"),
    ("packed", "প্যাকড", "Packed"),
    ("handed_to_courier", "কুরিয়ারে হস্তান্তর", "Handed to Courier"),
    ("out_for_delivery", "ডেলিভারির পথে", "Out for Delivery"),
    ("delivered", "ডেলিভার্ড", "Delivered"),
]


class PublicOrderTrackingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=512)
    order_number: str | None = Field(default=None, max_length=48)
    phone: str | None = Field(default=None, max_length=32)


class PublicOrderTrackingItem(BaseModel):
    title: str
    variant_label: str = ""
    quantity: int
    unit_price: int
    line_total: int


class PublicOrderTrackingStep(BaseModel):
    key: str
    label_bn: str
    label_en: str
    completed: bool
    current: bool
    timestamp_dhaka: str | None = None


class PublicOrderTrackingResponse(BaseModel):
    """Customer-safe order tracking payload.

    NEVER exposes Implesia, wholesale, cost, or internal notes.
    """

    order_number: str
    status_key: str
    status_label_bn: str
    status_label_en: str
    placed_at_dhaka: str
    items: list[PublicOrderTrackingItem]
    subtotal: int
    shipping: int
    discount: int
    total: int
    delivery_summary: str
    courier_name: str | None = None
    tracking_code: str | None = None
    timeline: list[PublicOrderTrackingStep]
    shop_name: str
    shop_phone: str
    show_powered_by: bool


class PartnerOrderTrackingLinkResponse(BaseModel):
    order_number: str
    tracking_url: str
    message_bn: str
    whatsapp_url: str


def _normalize_bd_phone(raw: str | None) -> str:
    digits = re.sub(r"\D+", "", str(raw or ""))
    if digits.startswith("880") and len(digits) == 13:
        digits = "0" + digits[3:]
    elif digits.startswith("88") and len(digits) == 13:
        digits = digits[2:]
    return digits


def _format_dhaka(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(DHAKA_TZ).strftime("%d %b %Y, %I:%M %p")


def _sign_tracking_payload(payload_b64: str) -> str:
    secret = settings.secret_key.encode("utf-8")
    return hmac.new(secret, f"sf-track:{payload_b64}".encode(), hashlib.sha256).hexdigest()


def create_order_tracking_token(store_slug: str, order_number: str) -> str:
    raw = json.dumps(
        {"s": store_slug.strip().lower(), "o": order_number.strip().upper()},
        separators=(",", ":"),
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{b64}.{_sign_tracking_payload(b64)}"


def verify_order_tracking_token(store_slug: str, token: str) -> str | None:
    parts = token.strip().split(".")
    if len(parts) != 2:
        return None
    b64, sig = parts
    if not hmac.compare_digest(sig, _sign_tracking_payload(b64)):
        return None
    padded = b64 + "=" * (-len(b64) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if str(data.get("s", "")).lower() != store_slug.strip().lower():
        return None
    order_num = str(data.get("o", "")).strip()
    return order_num or None


def map_order_status_to_timeline(
    raw_status: str,
    *,
    courier_status: str | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> tuple[str, str, str, list[PublicOrderTrackingStep]]:
    """Map internal/courier status to friendly Bangla+English timeline without leaking raw codes."""
    st = (raw_status or "").strip().lower()
    cst = (courier_status or "").strip().lower()

    if st in ("cancelled", "returned"):
        key, bn, en, _rank = _STATUS_MAP[st]
        steps = [
            PublicOrderTrackingStep(
                key="placed",
                label_bn="অর্ডার গৃহীত",
                label_en="Order Placed",
                completed=True,
                current=False,
                timestamp_dhaka=_format_dhaka(created_at),
            ),
            PublicOrderTrackingStep(
                key=key,
                label_bn=bn,
                label_en=en,
                completed=True,
                current=True,
                timestamp_dhaka=_format_dhaka(updated_at),
            ),
        ]
        return key, bn, en, steps

    effective = st
    out_hints = ("out_for_delivery", "delivery_rider", "delivering")
    if st == "shipped" and any(k in cst for k in out_hints):
        effective = "out_for_delivery"
    elif "delivered" in cst and st != "cancelled":
        effective = "delivered"

    key, bn, en, rank = _STATUS_MAP.get(
        effective, ("placed", "অর্ডার প্রক্রিয়াধীন", "Order Processing", 0)
    )
    steps = []
    for idx, (skey, sbn, sen) in enumerate(_TIMELINE_STEPS):
        if idx == 0:
            ts = _format_dhaka(created_at)
        elif idx == rank:
            ts = _format_dhaka(updated_at)
        else:
            ts = None
        steps.append(
            PublicOrderTrackingStep(
                key=skey,
                label_bn=sbn,
                label_en=sen,
                completed=idx <= rank,
                current=idx == rank,
                timestamp_dhaka=ts,
            )
        )
    return key, bn, en, steps


_GENERIC_NOT_FOUND = (
    "অর্ডারটি খুঁজে পাওয়া যায়নি। অর্ডার নম্বর এবং ফোন নম্বর সঠিকভাবে দিন।"
)


async def lookup_public_store_order_tracking(
    db: AsyncSession,
    slug: str,
    payload: PublicOrderTrackingRequest,
) -> PublicOrderTrackingResponse:
    norm_slug = slug.strip().lower()
    store = await db.scalar(
        select(DropshipperStore).where(
            DropshipperStore.slug == norm_slug,
            DropshipperStore.is_published.is_(True),
        )
    )
    if store is None:
        raise NotFoundError("এই স্টোরটি বর্তমানে উপলব্ধ নয়।")

    target_order_num: str | None = None
    verified_by_token = False

    if payload.token and payload.token.strip():
        target_order_num = verify_order_tracking_token(norm_slug, payload.token)
        if target_order_num is None:
            raise NotFoundError(_GENERIC_NOT_FOUND)
        verified_by_token = True
    else:
        if not payload.order_number or not payload.phone:
            raise NotFoundError(_GENERIC_NOT_FOUND)
        target_order_num = payload.order_number.strip().upper()

    order = (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(
                Order.number == target_order_num,
                Order.dropshipper_id == store.dropshipper_id,
            )
        )
    ).scalar_one_or_none()

    if order is None:
        raise NotFoundError(_GENERIC_NOT_FOUND)

    if not verified_by_token:
        supplied_phone = _normalize_bd_phone(payload.phone)
        stored_phone = _normalize_bd_phone(order.phone)
        if not supplied_phone or not hmac.compare_digest(supplied_phone, stored_phone):
            raise NotFoundError(_GENERIC_NOT_FOUND)

    shipment = await db.scalar(
        select(CourierShipment)
        .where(CourierShipment.order_id == order.id)
        .order_by(CourierShipment.created_at.desc())
        .limit(1)
    )

    status_key, status_bn, status_en, timeline = map_order_status_to_timeline(
        order.status,
        courier_status=shipment.delivery_status if shipment else None,
        created_at=order.created_at,
        updated_at=order.updated_at,
    )

    plan_features = await dropship_subscription_service.get_public_store_plan_features(
        db, store.dropshipper_id
    )
    brand = store.brand_config if isinstance(store.brand_config, dict) else {}
    shop_name = str(brand.get("shop_name") or store.slug)
    shop_phone = str(brand.get("phone") or brand.get("whatsapp") or "")

    items: list[PublicOrderTrackingItem] = []
    for it in order.items or []:
        sel_parts: list[str] = []
        for entry in it.selection or []:
            if isinstance(entry, dict):
                val = entry.get("value") or entry.get("label") or ""
                if val:
                    sel_parts.append(str(val))
            elif entry:
                sel_parts.append(str(entry))
        items.append(
            PublicOrderTrackingItem(
                title=it.title,
                variant_label=" / ".join(sel_parts),
                quantity=int(it.quantity),
                unit_price=int(it.unit_price),
                line_total=int(it.line_total),
            )
        )
    delivery_parts = [p for p in (order.area, order.district) if p and p.strip()]
    delivery_summary = ", ".join(delivery_parts) if delivery_parts else "Bangladesh"
    discount_total = int(order.coupon_discount or 0) + int(order.manual_discount or 0)
    courier_name = (
        shipment.provider.title()
        if shipment and shipment.provider
        else (order.courier_name.strip() or None)
    )
    tracking_code = (
        shipment.tracking_code
        if shipment and shipment.tracking_code
        else (order.tracking_number.strip() or None)
    )

    return PublicOrderTrackingResponse(
        order_number=order.number,
        status_key=status_key,
        status_label_bn=status_bn,
        status_label_en=status_en,
        placed_at_dhaka=_format_dhaka(order.created_at) or "",
        items=items,
        subtotal=int(order.subtotal),
        shipping=int(order.shipping),
        discount=discount_total,
        total=int(order.total),
        delivery_summary=delivery_summary,
        courier_name=courier_name,
        tracking_code=tracking_code,
        timeline=timeline,
        shop_name=shop_name,
        shop_phone=shop_phone,
        show_powered_by=not bool(plan_features.hide_powered_by),
    )


async def get_partner_order_tracking_link(
    db: AsyncSession,
    user: User,
    order_number: str,
    *,
    origin: str | None = None,
) -> PartnerOrderTrackingLinkResponse:
    order = await db.scalar(
        select(Order).where(
            Order.number == order_number.strip().upper(),
            Order.dropshipper_id == user.id,
        )
    )
    if order is None:
        raise NotFoundError("Order not found.")

    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None:
        raise NotFoundError("Storefront not found.")

    base = (origin or settings.admin_base_url or "https://implesiamart.com").strip().rstrip("/")
    token = create_order_tracking_token(store.slug, order.number)
    tracking_url = f"{base}/s/{store.slug}/order-status?token={token}"

    brand = store.brand_config if isinstance(store.brand_config, dict) else {}
    shop_name = str(brand.get("shop_name") or store.slug)
    message_bn = (
        f"আসসালামু আলাইকুম! {shop_name} থেকে আপনার অর্ডার #{order.number}-এর "
        f"লাইভ আপডেট দেখতে নিচের লিংকে ক্লিক করুন:\n{tracking_url}"
    )
    phone_digits = _normalize_bd_phone(order.phone)
    wa_target = f"88{phone_digits}" if phone_digits.startswith("0") else phone_digits
    whatsapp_url = (
        f"https://wa.me/{wa_target}?text={quote(message_bn)}"
        if wa_target
        else f"https://wa.me/?text={quote(message_bn)}"
    )
    return PartnerOrderTrackingLinkResponse(
        order_number=order.number,
        tracking_url=tracking_url,
        message_bn=message_bn,
        whatsapp_url=whatsapp_url,
    )
