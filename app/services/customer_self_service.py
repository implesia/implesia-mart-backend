"""Phase 6B customer self-service: self-cancel, return/replacement requests & reorder."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import BackgroundTasks, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.models.notification import CustomerNotification
from app.models.order import Order, OrderStatus
from app.models.product import Product, ProductVariant, StockStatus
from app.models.return_request import CustomerReturnRequest, ReturnRequestStatus
from app.models.user import User
from app.schemas.customer_self_service import (
    AdminReturnReviewRequest,
    CustomerReorderItem,
    CustomerReorderResponse,
    CustomerReturnCreateRequest,
    CustomerReturnListResponse,
    CustomerReturnPhotoUploadResponse,
    CustomerReturnRead,
    CustomerSelfCancelResponse,
)
from app.schemas.order import OrderUpdate
from app.services import cart_service, order_service, private_kyc_storage, telegram_notify


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


async def self_cancel_order(
    db: AsyncSession,
    *,
    user: User,
    order_number: str,
    reason: str,
    background: BackgroundTasks | None = None,
) -> CustomerSelfCancelResponse:
    """Allow customer to cancel their own order while it is still in 'new' status.

    Delegates to ``order_service.update_order`` so stock restoration, coupon
    rollback, activity logging, and Telegram cancel alerts run through the
    single canonical cancel path.
    """
    order = (
        await db.execute(
            select(Order).where(Order.number == order_number.strip(), Order.user_id == user.id)
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    if order.status != OrderStatus.NEW:
        raise ConflictError(
            "Only new orders can be self-cancelled. Please contact support for assistance.",
            code="order_cannot_self_cancel",
        )

    cleaned_reason = reason.strip()
    note_line = f"[Customer self-cancel] {cleaned_reason}"
    merged_notes = f"{order.notes}\n{note_line}".strip() if order.notes else note_line

    updated = await order_service.update_order(
        db,
        order.id,
        OrderUpdate(status=OrderStatus.CANCELLED, notes=merged_notes),
        actor=user,
        background=background,
    )
    return CustomerSelfCancelResponse(
        order_number=updated.number,
        status=str(updated.status),
        message="Your order has been cancelled.",
    )


async def upload_return_photo(
    *,
    user: User,
    upload: UploadFile,
    api_base_url: str | None = None,
) -> CustomerReturnPhotoUploadResponse:
    """Store a return/replacement evidence photo in private storage (NEVER public)."""
    data = await private_kyc_storage.read_kyc_image(upload)
    key = private_kyc_storage.store_return_photo(data, user_id=user.id)
    token = private_kyc_storage.create_return_upload_token(key, user_id=user.id)
    preview_url, expires_at, _ttl = private_kyc_storage.create_signed_url(
        key, api_base_url=api_base_url
    )
    return CustomerReturnPhotoUploadResponse(
        upload_token=token,
        preview_url=preview_url,
        expires_at=expires_at,
    )


def _decode_photo_keys(raw: list[str] | str | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(k) for k in raw if isinstance(k, str) and k.strip()]
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(k) for k in parsed if isinstance(k, str) and k.strip()]
    except Exception:
        pass
    return []


def _serialize_return(
    row: CustomerReturnRequest,
    *,
    order: Order | None,
    include_signed_urls: bool = False,
    api_base_url: str | None = None,
) -> CustomerReturnRead:
    keys = _decode_photo_keys(row.photo_keys_json)
    photo_urls: list[str] = []
    if include_signed_urls:
        for key in keys:
            try:
                url, _exp, _ttl = private_kyc_storage.create_signed_url(
                    key, api_base_url=api_base_url
                )
                photo_urls.append(url)
            except Exception:
                continue
    return CustomerReturnRead(
        id=row.id,
        order_id=row.order_id,
        order_number=order.number if order is not None else "",
        customer_name=order.customer_name if order is not None else "",
        customer_phone=order.phone if order is not None else "",
        request_type=row.request_type,
        reason=row.reason,
        status=row.status,
        admin_note=row.admin_note,
        photo_count=len(keys),
        photo_urls=photo_urls,
        created_at=row.created_at,
        reviewed_at=row.reviewed_at,
    )


def _build_return_telegram_message(order: Order, row: CustomerReturnRequest) -> str:
    kind_label = "Replacement" if row.request_type == "replacement" else "Return"
    customer_name = telegram_notify.escape_html(order.customer_name)
    customer_phone = telegram_notify.escape_html(order.phone)
    lines = [
        f"<b>New customer {kind_label.lower()} request</b>",
        f"Order: #{telegram_notify.escape_html(order.number)}",
        f"Customer: {customer_name} ({customer_phone})",
        f"Reason: {telegram_notify.escape_html(row.reason[:300])}",
        "Note: No automatic refund issued. Review in Admin Returns Queue.",
    ]
    url = telegram_notify.admin_order_url(order.id)
    if url:
        lines.append(f'<a href="{url}">Open Order</a>')
    return "\n".join(lines)


async def create_return_request(
    db: AsyncSession,
    *,
    user: User,
    order_number: str,
    payload: CustomerReturnCreateRequest,
    background: BackgroundTasks | None = None,
    api_base_url: str | None = None,
) -> CustomerReturnRead:
    """Submit a return or replacement request within the configurable return window.

    Does NOT issue any automatic refund. Queues an admin Telegram alert.
    """
    order = (
        await db.execute(
            select(Order).where(Order.number == order_number.strip(), Order.user_id == user.id)
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    if order.status != OrderStatus.DELIVERED:
        raise UnprocessableError(
            "Return or replacement requests can only be submitted for delivered orders.",
            code="order_not_delivered",
        )

    delivered_at = order.delivered_at
    if delivered_at is None:
        raise UnprocessableError(
            "Delivery timestamp is missing for this order. Please contact support.",
            code="return_window_unavailable",
        )

    window_days = max(1, int(settings.return_window_days))
    deadline = _ensure_aware(delivered_at) + timedelta(days=window_days)
    if datetime.now(UTC) > deadline:
        raise UnprocessableError(
            f"The {window_days}-day return/replacement window has expired for this order.",
            code="return_window_expired",
        )

    existing = (
        await db.execute(
            select(CustomerReturnRequest).where(
                CustomerReturnRequest.order_id == order.id,
                CustomerReturnRequest.status.in_(
                    (ReturnRequestStatus.PENDING.value, ReturnRequestStatus.APPROVED.value)
                ),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            "An active return/replacement request already exists for this order.",
            code="return_request_exists",
        )

    verified_keys: list[str] = []
    for token in payload.photo_tokens:
        key = private_kyc_storage.verify_return_upload_token(token, user_id=user.id)
        verified_keys.append(key)

    row = CustomerReturnRequest(
        order_id=order.id,
        user_id=user.id,
        request_type=payload.request_type,
        reason=payload.reason.strip(),
        photo_keys_json=verified_keys,
        status=ReturnRequestStatus.PENDING.value,
        admin_note="",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)

    if telegram_notify.enabled():
        msg = _build_return_telegram_message(order, row)
        if background is not None:
            background.add_task(telegram_notify.send_message, f"return:{order.number}", msg)
        else:
            await telegram_notify.send_message(f"return:{order.number}", msg)

    return _serialize_return(row, order=order, include_signed_urls=True, api_base_url=api_base_url)


async def list_my_return_requests(
    db: AsyncSession,
    *,
    user: User,
    api_base_url: str | None = None,
) -> CustomerReturnListResponse:
    rows = list(
        (
            await db.scalars(
                select(CustomerReturnRequest)
                .where(CustomerReturnRequest.user_id == user.id)
                .order_by(CustomerReturnRequest.created_at.desc())
            )
        ).all()
    )
    order_ids = [r.order_id for r in rows]
    orders_by_id: dict[uuid.UUID, Order] = {}
    if order_ids:
        orders = (await db.scalars(select(Order).where(Order.id.in_(order_ids)))).all()
        orders_by_id = {o.id: o for o in orders}

    return CustomerReturnListResponse(
        items=[
            _serialize_return(
                r,
                order=orders_by_id.get(r.order_id),
                include_signed_urls=True,
                api_base_url=api_base_url,
            )
            for r in rows
        ]
    )


async def admin_list_return_requests(
    db: AsyncSession,
    *,
    status: str | None = None,
    api_base_url: str | None = None,
) -> CustomerReturnListResponse:
    stmt = select(CustomerReturnRequest).order_by(CustomerReturnRequest.created_at.desc())
    if status and status.strip():
        stmt = stmt.where(CustomerReturnRequest.status == status.strip())
    rows = list((await db.scalars(stmt.limit(200))).all())
    order_ids = [r.order_id for r in rows]
    orders_by_id: dict[uuid.UUID, Order] = {}
    if order_ids:
        orders = (await db.scalars(select(Order).where(Order.id.in_(order_ids)))).all()
        orders_by_id = {o.id: o for o in orders}

    return CustomerReturnListResponse(
        items=[
            _serialize_return(
                r,
                order=orders_by_id.get(r.order_id),
                include_signed_urls=True,
                api_base_url=api_base_url,
            )
            for r in rows
        ]
    )


async def admin_review_return_request(
    db: AsyncSession,
    *,
    return_id: uuid.UUID,
    payload: AdminReturnReviewRequest,
    actor: User,
    api_base_url: str | None = None,
) -> CustomerReturnRead:
    """Update a return/replacement request status. Never issues an automatic refund."""
    row = await db.get(CustomerReturnRequest, return_id)
    if row is None:
        raise NotFoundError("Return request not found")

    row.status = payload.status
    row.admin_note = payload.admin_note.strip()
    row.reviewed_by = actor.id
    row.reviewed_at = datetime.now(UTC)

    order = await db.get(Order, row.order_id)
    order_num = order.number if order is not None else str(row.order_id)
    status_titles = {
        "approved": f"Return request approved (#{order_num})",
        "rejected": f"Return request rejected (#{order_num})",
        "completed": f"Return request completed (#{order_num})",
    }
    notif_msg = row.admin_note or f"Your {row.request_type} request status is now {row.status}."
    db.add(
        CustomerNotification(
            user_id=row.user_id,
            order_id=row.order_id,
            type="return_update",
            title=status_titles.get(row.status, f"Return update (#{order_num})"),
            message=notif_msg,
            language="en",
            is_read=False,
            action_url=f"/dashboard/orders?order={order_num}"[:500],
        )
    )
    await db.commit()
    await db.refresh(row)

    return _serialize_return(row, order=order, include_signed_urls=True, api_base_url=api_base_url)


async def reorder_past_order(
    db: AsyncSession,
    *,
    user: User,
    order_number: str,
) -> CustomerReorderResponse:
    """Add published, in-stock items from a past order to the user's cart at live prices."""
    order = (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.number == order_number.strip(), Order.user_id == user.id)
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    resolved_order_number = order.number
    raw_items = [
        (
            item.product_id,
            item.variant_id,
            item.title,
            item.slug,
            max(1, int(item.quantity)),
        )
        for item in order.items
    ]

    shopper = cart_service.Shopper(user=user)
    results: list[CustomerReorderItem] = []
    added_count = 0
    skipped_count = 0

    for item_product_id, item_variant_id, item_title, item_slug, item_qty in raw_items:
        product: Product | None = None
        if item_product_id is not None:
            product = await db.get(Product, item_product_id)
        if product is None and item_slug:
            product = (
                await db.execute(select(Product).where(Product.slug == item_slug))
            ).scalar_one_or_none()

        if product is None or not product.published:
            skipped_count += 1
            results.append(
                CustomerReorderItem(
                    product_id=item_product_id,
                    variant_id=item_variant_id,
                    title=item_title,
                    slug=item_slug,
                    quantity=item_qty,
                    current_price=None,
                    added=False,
                    skipped_reason="unavailable",
                )
            )
            continue

        variant: ProductVariant | None = None
        if item_variant_id is not None:
            variant = await db.get(ProductVariant, item_variant_id)
            if variant is None or not variant.is_active or variant.product_id != product.id:
                variant = None

        prod_id = product.id
        prod_title = product.title
        prod_slug = product.slug
        prod_status = product.status
        prod_qty = product.quantity
        var_id = variant.id if variant is not None else None
        live_price = int(variant.price if variant and variant.price else product.price)

        if prod_status != StockStatus.AVAILABLE or (prod_qty is not None and prod_qty <= 0):
            skipped_count += 1
            results.append(
                CustomerReorderItem(
                    product_id=prod_id,
                    variant_id=var_id,
                    title=prod_title,
                    slug=prod_slug,
                    quantity=item_qty,
                    current_price=live_price,
                    added=False,
                    skipped_reason="out_of_stock",
                )
            )
            continue

        try:
            await cart_service.add_item(
                db,
                shopper,
                prod_id,
                item_qty,
                [],
                variant_id=var_id,
            )
            added_count += 1
            results.append(
                CustomerReorderItem(
                    product_id=prod_id,
                    variant_id=var_id,
                    title=prod_title,
                    slug=prod_slug,
                    quantity=item_qty,
                    current_price=live_price,
                    added=True,
                )
            )
        except Exception:
            skipped_count += 1
            results.append(
                CustomerReorderItem(
                    product_id=prod_id,
                    variant_id=var_id,
                    title=prod_title,
                    slug=prod_slug,
                    quantity=item_qty,
                    current_price=live_price,
                    added=False,
                    skipped_reason="out_of_stock",
                )
            )

    return CustomerReorderResponse(
        order_number=resolved_order_number,
        added_count=added_count,
        skipped_count=skipped_count,
        items=results,
    )
