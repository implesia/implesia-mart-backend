"""Dropshipper order quote, atomic placement, order listing, tracking & fraud-check."""

from __future__ import annotations

import contextlib
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import BackgroundTasks
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings as app_settings
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.models.courier import CourierShipment
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.order import (
    ActivityAction,
    Order,
    OrderIdempotency,
    OrderItem,
    OrderOrigin,
    OrderSource,
    OrderStatus,
)
from app.models.product import Product, ProductVariant, StockStatus
from app.models.user import User
from app.schemas.common import page_count
from app.schemas.customer import normalize_bd_phone
from app.schemas.customer_report import CourierCheck
from app.schemas.dropshipping import (
    DropshipOrderCreateRequest,
    DropshipOrderDetail,
    DropshipOrderItemRead,
    DropshipOrderListResponse,
    DropshipOrderQuoteLine,
    DropshipOrderQuoteRequest,
    DropshipOrderQuoteResponse,
    DropshipOrderSummary,
    DropshipOrderTrackingEvent,
    DropshipOrderTrackingResponse,
)
from app.services import (
    delivery_service,
    dropship_wallet_service,
    dropshipping_service,
    inventory_service,
    order_service,
    pricing_service,
    telegram_notify,
)
from app.services.courier import service as courier_service

logger = logging.getLogger(__name__)


@dataclass
class _ValidatedLine:
    product: Product
    variant: ProductVariant | None
    quantity: int
    wholesale_price: int
    selling_price: int
    weight_grams: int
    sku: str
    title: str


def _dropship_actor(user: User) -> str:
    return f"dropshipper:{user.id}"


def _order_to_summary(order: Order, *, needs_admin_review: bool = False) -> DropshipOrderSummary:
    items = list(order.items or [])
    return DropshipOrderSummary(
        id=order.id,
        number=order.number,
        status=order.status,
        customer_name=order.customer_name,
        phone=order.phone,
        district=order.district,
        area=order.area,
        customer_subtotal=order.subtotal,
        shipping=order.shipping,
        customer_total=order.total,
        wholesale_total=int(order.dropship_wholesale_total or 0),
        platform_fee=int(order.dropship_platform_fee or 0),
        profit_amount=int(order.dropship_profit_amount or 0),
        courier_name=order.courier_name,
        tracking_number=order.tracking_number,
        items_count=sum(i.quantity for i in items) or len(items),
        first_item_title=items[0].title if items else None,
        first_item_image=items[0].image_src if items else None,
        created_at=order.created_at,
        delivered_at=order.delivered_at,
        returned_at=order.returned_at,
        fulfillment_owner=order.fulfillment_owner,
        partner_fulfillment_status=order.partner_fulfillment_status,
        sent_to_implesia_at=order.sent_to_implesia_at,
        needs_admin_review=needs_admin_review,
    )


def _order_to_detail(order: Order, *, needs_admin_review: bool = False) -> DropshipOrderDetail:
    summary = _order_to_summary(order, needs_admin_review=needs_admin_review)
    threshold = int(app_settings.dropship_low_profit_warning_threshold)
    low_warn = 0 <= summary.profit_amount < threshold
    return DropshipOrderDetail(
        **summary.model_dump(),
        address=order.address,
        note=order.notes,
        delivery_zone=order.delivery_zone,
        white_label_shop_name=order.white_label_shop_name,
        white_label_shop_phone=order.white_label_shop_phone,
        white_label_logo_url=order.white_label_logo_url,
        items=[
            DropshipOrderItemRead(
                id=item.id,
                product_id=item.product_id,
                variant_id=item.variant_id,
                title=item.title,
                slug=item.slug,
                image_src=item.image_src,
                sku=item.sku,
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=item.line_total,
            )
            for item in (order.items or [])
        ],
        low_profit_warning=low_warn,
        low_profit_threshold=threshold if low_warn else None,
    )


async def _validate_items_and_compute(
    db: AsyncSession,
    payload: DropshipOrderQuoteRequest,
    profile: DropshipperProfile,
    *,
    check_stock: bool = True,
    reject_negative_profit: bool = True,
) -> tuple[list[_ValidatedLine], DropshipOrderQuoteResponse]:
    settings = await dropshipping_service.get_settings_row(db)
    if not settings.enabled:
        raise PermissionDeniedError("Dropshipping program is currently disabled")
    if profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Only approved dropshippers can quote or place orders")

    product_ids = list({item.product_id for item in payload.items})
    products_list = (await db.scalars(select(Product).where(Product.id.in_(product_ids)))).all()
    products_by_id = {p.id: p for p in products_list}

    variants_list = (
        await db.scalars(select(ProductVariant).where(ProductVariant.product_id.in_(product_ids)))
    ).all()
    variants_by_product: dict[uuid.UUID, list[ProductVariant]] = {}
    for v in variants_list:
        variants_by_product.setdefault(v.product_id, []).append(v)

    validated: list[_ValidatedLine] = []
    quote_lines: list[DropshipOrderQuoteLine] = []
    total_weight_grams = 0
    wholesale_total = 0
    customer_subtotal = 0

    for item in payload.items:
        product = products_by_id.get(item.product_id)
        if product is None or not product.published:
            raise UnprocessableError("One or more products are unavailable")
        if not product.allow_dropshipping:
            raise UnprocessableError(f"'{product.title}' is not enabled for dropshipping")
        if product.status != StockStatus.AVAILABLE.value:
            raise UnprocessableError(f"'{product.title}' is currently out of stock")

        variant: ProductVariant | None = None
        if product.has_variants:
            if item.variant_id is None:
                raise UnprocessableError(f"Please select a variant for '{product.title}'")
            variant = next(
                (v for v in variants_by_product.get(product.id, []) if v.id == item.variant_id),
                None,
            )
            if variant is None or not variant.is_active:
                raise UnprocessableError(f"Selected variant for '{product.title}' is unavailable")
            if check_stock and variant.quantity is not None and variant.quantity < item.quantity:
                raise UnprocessableError(f"Not enough stock for '{product.title}'")
            wholesale_price = (
                variant.dropship_price
                if variant.dropship_price is not None
                else product.dropship_price
            )
            weight_grams = (
                variant.weight_grams
                if variant.weight_grams is not None
                else (product.weight_grams or 0)
            )
            sku = variant.sku or ""
            label = " / ".join(variant.options.values()) if variant.options else ""
            title = f"{product.title} ({label})" if label else product.title
        else:
            if item.variant_id is not None:
                raise UnprocessableError(f"'{product.title}' does not use variants")
            if check_stock and product.quantity is not None and product.quantity < item.quantity:
                raise UnprocessableError(f"Not enough stock for '{product.title}'")
            wholesale_price = product.dropship_price
            weight_grams = product.weight_grams or 0
            sku = ""
            title = product.title

        if wholesale_price is None:
            raise UnprocessableError(f"'{product.title}' does not have a dropship price configured")

        if reject_negative_profit and item.selling_price < wholesale_price:
            raise UnprocessableError(
                f"Selling price for '{product.title}' (৳{item.selling_price}) "
                f"cannot be below wholesale price (৳{wholesale_price})"
            )
        if (
            reject_negative_profit
            and product.min_sell_price is not None
            and item.selling_price < product.min_sell_price
        ):
            raise UnprocessableError(
                f"Selling price for '{product.title}' must be at least ৳{product.min_sell_price}"
            )
        if product.max_sell_price is not None and item.selling_price > product.max_sell_price:
            raise UnprocessableError(
                f"Selling price for '{product.title}' cannot exceed ৳{product.max_sell_price}"
            )

        line_wholesale = wholesale_price * item.quantity
        line_selling = item.selling_price * item.quantity
        wholesale_total += line_wholesale
        customer_subtotal += line_selling
        total_weight_grams += max(0, int(weight_grams)) * item.quantity

        validated.append(
            _ValidatedLine(
                product=product,
                variant=variant,
                quantity=item.quantity,
                wholesale_price=wholesale_price,
                selling_price=item.selling_price,
                weight_grams=max(0, int(weight_grams)),
                sku=sku,
                title=title,
            )
        )
        quote_lines.append(
            DropshipOrderQuoteLine(
                product_id=product.id,
                variant_id=variant.id if variant else None,
                title=title,
                slug=product.slug,
                image_src=product.image_src,
                sku=sku,
                quantity=item.quantity,
                wholesale_price=wholesale_price,
                selling_price=item.selling_price,
                wholesale_total=line_wholesale,
                selling_total=line_selling,
                weight_grams=max(0, int(weight_grams)),
            )
        )

    rates = await delivery_service.fees(db)
    zone, _base, available = delivery_service.price_for(
        payload.district, payload.area, payload.delivery_zone, rates
    )
    if not available:
        raise UnprocessableError("Delivery is not available for this location")

    breakdown = delivery_service.calculate_weight_shipping(zone, total_weight_grams, rates)
    shipping = breakdown.total_fee
    weight_surcharge = breakdown.extra_weight_fee
    platform_fee_only = int(round(wholesale_total * settings.platform_fee_percent / 100))
    packaging_fee = int(settings.packaging_fee_flat)
    platform_fee = platform_fee_only + packaging_fee
    min_selling_price = wholesale_total + platform_fee
    customer_total = customer_subtotal + shipping
    profit_amount = customer_subtotal - wholesale_total - platform_fee

    if reject_negative_profit and profit_amount < 0:
        raise UnprocessableError(
            f"বিক্রয় মূল্য কমপক্ষে ৳{min_selling_price} হতে হবে (হোলসেল + ফি), "
            f"নাহলে প্রফিট নেগেটিভ হয়। / Selling price must be at least ৳{min_selling_price} "
            f"(wholesale + fees) so profit is not negative.",
            code="negative_profit",
        )

    low_profit_threshold = int(app_settings.dropship_low_profit_warning_threshold)
    low_profit_warning = 0 <= profit_amount < low_profit_threshold

    # Check soft warnings for quote UI
    blocked_reason: str | None = None
    if profile.available_balance < settings.negative_wallet_limit:
        blocked_reason = (
            f"Available wallet balance (৳{profile.available_balance}) is below the "
            f"৳{settings.negative_wallet_limit} limit. Clear dues via Wallet Top-Up."
        )
    elif profile.tier == DropshipperTier.NEW.value:
        active_orders = await dropship_wallet_service.count_active_dropship_orders(
            db, profile.user_id
        )
        if active_orders >= settings.new_seller_max_active_orders:
            blocked_reason = (
                f"New seller limit reached ({active_orders}/"
                f"{settings.new_seller_max_active_orders} active orders)."
            )

    from app.schemas.dropshipping import DropshipFeeBreakdown

    quote = DropshipOrderQuoteResponse(
        lines=quote_lines,
        delivery_zone=zone,
        total_weight_grams=total_weight_grams,
        shipping=shipping,
        weight_surcharge=weight_surcharge,
        wholesale_total=wholesale_total,
        platform_fee=platform_fee,
        customer_subtotal=customer_subtotal,
        customer_total=customer_total,
        profit_amount=profit_amount,
        can_place_order=blocked_reason is None,
        blocked_reason=blocked_reason,
        fee_breakdown=DropshipFeeBreakdown(
            platform_fee=platform_fee_only,
            packaging_fee=packaging_fee,
            min_selling_price=min_selling_price,
        ),
        low_profit_warning=low_profit_warning,
        low_profit_threshold=low_profit_threshold if low_profit_warning else None,
    )
    return validated, quote


async def quote_order(
    db: AsyncSession,
    user: User,
    payload: DropshipOrderQuoteRequest,
) -> DropshipOrderQuoteResponse:
    unlocked = await dropship_wallet_service.settle_matured_pending_profits(db, user.id)
    if unlocked != 0:
        await db.commit()

    profile = await dropship_wallet_service._lock_profile_by_user(db, user.id)
    if profile is None:
        raise PermissionDeniedError("Dropshipper profile not found")

    _lines, quote = await _validate_items_and_compute(db, payload, profile)
    return quote


async def _load_dropship_order(db: AsyncSession, order_id: uuid.UUID) -> Order:
    order = (
        await db.execute(
            select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")
    return order


async def _replay(db: AsyncSession, actor: str, key: str) -> Order | None:
    existing = (
        await db.execute(select(OrderIdempotency).where(OrderIdempotency.idempotency_key == key))
    ).scalar_one_or_none()
    if existing is None:
        return None
    if existing.actor != actor:
        raise ConflictError("This idempotency key was already used")
    return await _load_dropship_order(db, existing.order_id)


async def create_order_with_meta(
    db: AsyncSession,
    user: User,
    payload: DropshipOrderCreateRequest,
    idempotency_key: str,
    background: BackgroundTasks | None = None,
    *,
    notify_implesia: bool = True,
    skip_forward_guards: bool = False,
    allow_unheld_on_stock_shortage: bool = False,
    initial_partner_fulfillment_status: str | None = "sent_to_implesia",
    initial_forwarded_source: str | None = "partner",
    routing_source: str = "partner",
    order_origin: str = OrderOrigin.ONLINE.value,
) -> tuple[DropshipOrderDetail, bool, bool]:
    """Create a dropship order and return ``(detail, was_replayed, held_for_admin_review)``."""
    from app.services import dropship_routing_service

    key = order_service.require_idempotency_key(idempotency_key)
    actor = _dropship_actor(user)
    existing = await _replay(db, actor, key)
    if existing is not None:
        held = await dropship_routing_service.is_order_held_for_admin_review(db, existing.id)
        return _order_to_detail(existing, needs_admin_review=held), True, held

    telegram_notify.discard_low_stock(db)
    inventory_service.clear_pending_sales(db)

    await dropship_wallet_service.settle_matured_pending_profits(db, user.id)

    profile = await dropship_wallet_service._lock_profile_by_user(db, user.id)
    if skip_forward_guards:
        settings = await dropshipping_service.get_settings_row(db)
        if not settings.enabled:
            raise PermissionDeniedError("Dropshipping program is currently disabled")
        if profile is None or profile.status != DropshipperStatus.APPROVED.value:
            raise PermissionDeniedError("Only approved dropshippers can place orders")
    else:
        await dropship_routing_service.require_forward_guards(db, profile=profile)
        assert profile is not None

    is_storefront_auto = routing_source == "auto"
    validated, quote = await _validate_items_and_compute(
        db,
        payload,
        profile,
        check_stock=not allow_unheld_on_stock_shortage,
        reject_negative_profit=not is_storefront_auto,
    )

    below_wholesale = any(line.selling_price < line.wholesale_price for line in validated)
    below_min_sell = any(
        line.product.min_sell_price is not None and line.selling_price < line.product.min_sell_price
        for line in validated
    )
    negative_profit = quote.profit_amount < 0
    storefront_pricing_hold = is_storefront_auto and (
        negative_profit or below_wholesale or below_min_sell
    )
    pricing_hold_reasons: list[str] = []
    if negative_profit:
        pricing_hold_reasons.append("negative_profit")
    if below_wholesale:
        pricing_hold_reasons.append("below_wholesale")
    if below_min_sell:
        pricing_hold_reasons.append("below_min_sell_price")

    if storefront_pricing_hold:
        logger.warning(
            "dropship_storefront_pricing_hold_order dropshipper_id=%s shop=%s reasons=%s "
            "profit=%s subtotal=%s wholesale=%s platform_fee=%s",
            user.id,
            profile.shop_name,
            ",".join(pricing_hold_reasons),
            quote.profit_amount,
            quote.customer_subtotal,
            quote.wholesale_total,
            quote.platform_fee,
        )
        initial_partner_fulfillment_status = "pending_partner"
        initial_forwarded_source = None
        notify_implesia = False

    phone = payload.phone.strip()
    with contextlib.suppress(ValueError):
        phone = normalize_bd_phone(phone)

    can_claim_stock = True
    if allow_unheld_on_stock_shortage:
        for line in validated:
            avail = line.variant.quantity if line.variant is not None else line.product.quantity
            if avail is not None and avail < line.quantity:
                can_claim_stock = False
                break

    rules = await pricing_service.store_rules(db)
    order_items: list[OrderItem] = []
    if can_claim_stock:
        for line in validated:
            _priced_line, title, slug, image_src, sku = await order_service._claim(
                db,
                line.product,
                line.variant,
                line.quantity,
                rules,
                enforce_limits=False,
            )
            order_items.append(
                OrderItem(
                    product_id=line.product.id,
                    variant_id=line.variant.id if line.variant else None,
                    title=line.title or title,
                    slug=slug,
                    image_src=image_src,
                    sku=line.sku or sku,
                    unit_price=line.selling_price,
                    regular_price=line.selling_price,
                    quantity=line.quantity,
                    line_total=line.selling_price * line.quantity,
                    unit_cost=line.product.cost_price,
                )
            )
    else:
        for line in validated:
            order_items.append(
                OrderItem(
                    product_id=line.product.id,
                    variant_id=line.variant.id if line.variant else None,
                    title=line.title or line.product.title,
                    slug=line.product.slug,
                    image_src=line.product.image_src,
                    sku=line.sku,
                    unit_price=line.selling_price,
                    regular_price=line.selling_price,
                    quantity=line.quantity,
                    line_total=line.selling_price * line.quantity,
                    unit_cost=line.product.cost_price,
                )
            )

    now = datetime.now(UTC)
    sent_now = initial_partner_fulfillment_status == "sent_to_implesia"
    number = await order_service._number(db)
    order = Order(
        number=number,
        source=OrderSource.DIRECT.value,
        status=OrderStatus.NEW.value,
        origin=order_origin,
        channel="dropship",
        dropshipper_id=user.id,
        user_id=None,
        customer_name=payload.customer_name,
        phone=phone,
        district=payload.district.strip()
        or delivery_service.default_district_for_zone(quote.delivery_zone),
        area=payload.area.strip(),
        address=payload.address,
        notes=payload.note,
        delivery_zone=quote.delivery_zone,
        subtotal=quote.customer_subtotal,
        shipping=quote.shipping,
        total=quote.customer_total,
        total_weight_grams=quote.total_weight_grams,
        due_amount=quote.customer_total,
        payment_method="cod",
        inventory_held=can_claim_stock,
        fulfillment_owner="implesia",
        partner_fulfillment_status=initial_partner_fulfillment_status,
        sent_to_implesia_at=now if sent_now else None,
        forwarded_source=initial_forwarded_source if sent_now else None,
        dropship_wholesale_total=quote.wholesale_total,
        dropship_platform_fee=quote.platform_fee,
        dropship_profit_amount=quote.profit_amount,
        white_label_shop_name=profile.shop_name,
        white_label_shop_phone=profile.shop_phone,
        white_label_logo_url=profile.shop_logo_url,
        items=order_items,
    )
    db.add(order)
    await db.flush()

    activity_detail: dict[str, Any] = {
        "origin": order_origin,
        "channel": "dropship",
        "dropshipper_id": str(user.id),
        "shop_name": profile.shop_name,
        "partner_fulfillment_status": initial_partner_fulfillment_status,
    }
    if sent_now and initial_forwarded_source:
        activity_detail["forwarded_by"] = initial_forwarded_source
        activity_detail["forwarded_at"] = now.isoformat()
    if storefront_pricing_hold:
        activity_detail["needs_admin_review"] = True
        activity_detail["pricing_hold"] = True
        activity_detail["pricing_hold_reasons"] = pricing_hold_reasons
        if negative_profit:
            activity_detail["negative_profit_hold"] = True

    order_service.log_activity(
        db,
        order.id,
        user.id,
        ActivityAction.CREATED,
        f"Dropship order placed by {profile.shop_name}",
        activity_detail,
    )
    if storefront_pricing_hold:
        order_service.log_activity(
            db,
            order.id,
            None,
            ActivityAction.NOTE_CHANGED,
            (
                "Storefront order accepted below pricing floor; "
                "held as pending_partner for partner/admin review"
            ),
            {
                "needs_admin_review": True,
                "reason": ",".join(pricing_hold_reasons),
                "reasons": pricing_hold_reasons,
                "profit_amount": quote.profit_amount,
                "wholesale_total": quote.wholesale_total,
                "platform_fee": quote.platform_fee,
            },
        )
    if can_claim_stock:
        inventory_service.attach_pending_sales(db, order.id)
    db.add(OrderIdempotency(actor=actor, idempotency_key=key, order_id=order.id))

    order_id = order.id
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        telegram_notify.discard_low_stock(db)
        replayed = await _replay(db, actor, key)
        if replayed is not None:
            held = await dropship_routing_service.is_order_held_for_admin_review(db, replayed.id)
            return _order_to_detail(replayed, needs_admin_review=held), True, held
        raise ConflictError("Could not place the order. Try again.") from None

    db.expire_all()
    loaded = await _load_dropship_order(db, order_id)

    if notify_implesia:
        source_val = (
            routing_source
            if routing_source in ("auto", "partner", "admin", "offline")
            else "partner"
        )
        await dropship_routing_service.notify_implesia_dropship_order(
            db,
            background,
            loaded,
            source=source_val,  # type: ignore[arg-type]
        )
    telegram_notify.flush_low_stock(db, background)
    return (
        _order_to_detail(loaded, needs_admin_review=storefront_pricing_hold),
        False,
        storefront_pricing_hold,
    )


async def create_order(
    db: AsyncSession,
    user: User,
    payload: DropshipOrderCreateRequest,
    idempotency_key: str,
    background: BackgroundTasks | None = None,
) -> DropshipOrderDetail:
    detail, _replayed, _held = await create_order_with_meta(
        db,
        user,
        payload,
        idempotency_key=idempotency_key,
        background=background,
    )
    return detail


async def list_orders(
    db: AsyncSession,
    user: User,
    *,
    status: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> DropshipOrderListResponse:
    from app.services import dropship_routing_service

    conds: list[Any] = [Order.dropshipper_id == user.id]
    if status:
        conds.append(Order.status == status)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        conds.append(
            func.lower(Order.number).like(term)
            | func.lower(Order.customer_name).like(term)
            | func.lower(Order.phone).like(term)
        )

    total = int(await db.scalar(select(func.count(Order.id)).where(*conds)) or 0)
    orders = (
        await db.scalars(
            select(Order)
            .options(selectinload(Order.items))
            .where(*conds)
            .order_by(Order.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    pending_partner_ids = [
        o.id for o in orders if o.partner_fulfillment_status == "pending_partner"
    ]
    held_ids = (
        await dropship_routing_service.get_orders_held_for_admin_review(db, pending_partner_ids)
        if pending_partner_ids
        else set()
    )
    return DropshipOrderListResponse(
        items=[_order_to_summary(o, needs_admin_review=(o.id in held_ids)) for o in orders],
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
    )


def _match_order_ref_clause(order_ref: str) -> Any:
    try:
        parsed_uuid = uuid.UUID(order_ref)
    except ValueError:
        return Order.number == order_ref
    return (Order.id == parsed_uuid) | (Order.number == order_ref)


def _build_tracking_response(
    order: Order, shipment: CourierShipment | None
) -> DropshipOrderTrackingResponse:
    events: list[DropshipOrderTrackingEvent] = []
    if shipment is not None and isinstance(shipment.tracking_events, list):
        for ev in shipment.tracking_events:
            if isinstance(ev, dict):
                events.append(
                    DropshipOrderTrackingEvent(
                        status=str(ev.get("status") or ""),
                        message=str(ev.get("message") or ""),
                        timestamp=ev.get("timestamp"),
                        source=str(ev.get("source") or "courier"),
                    )
                )
    return DropshipOrderTrackingResponse(
        order_number=order.number,
        order_status=order.status,
        courier_name=order.courier_name,
        tracking_number=order.tracking_number,
        consignment_id=shipment.consignment_id if shipment else None,
        delivery_status=shipment.delivery_status if shipment else None,
        return_status=shipment.return_status if shipment else None,
        is_final=bool(shipment.is_final) if shipment else False,
        is_return_received=bool(shipment.is_return_received) if shipment else False,
        last_synced_at=shipment.last_synced_at if shipment else None,
        events=events,
    )


async def get_order(db: AsyncSession, user: User, order_number: str) -> DropshipOrderDetail:
    from app.models.dropshipping import DropshipperWalletTransaction, WalletEntryType
    from app.schemas.dropshipping import DropshipOrderWalletEntryRead
    from app.services import dropship_routing_service

    order = (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(_match_order_ref_clause(order_number), Order.dropshipper_id == user.id)
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    held = (
        await dropship_routing_service.is_order_held_for_admin_review(db, order.id)
        if order.partner_fulfillment_status == "pending_partner"
        else False
    )
    detail = _order_to_detail(order, needs_admin_review=held)

    wallet_rows = list(
        (
            await db.scalars(
                select(DropshipperWalletTransaction)
                .where(
                    DropshipperWalletTransaction.order_id == order.id,
                    DropshipperWalletTransaction.dropshipper_id == user.id,
                )
                .order_by(DropshipperWalletTransaction.created_at.asc())
            )
        ).all()
    )
    shipment = (
        await db.execute(
            select(CourierShipment)
            .where(CourierShipment.order_id == order.id)
            .order_by(CourierShipment.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    profit_unlock_at: datetime | None = None
    profit_unlocked_at: datetime | None = None
    rto_debit_amount = 0
    has_pending = False
    has_unlocked = False
    has_clawback = False

    entries: list[DropshipOrderWalletEntryRead] = []
    for row in wallet_rows:
        entries.append(
            DropshipOrderWalletEntryRead(
                id=row.id,
                entry_type=row.entry_type,
                amount=int(row.amount or 0),
                balance_bucket=row.balance_bucket,
                unlock_at=row.unlock_at,
                unlocked_at=row.unlocked_at,
                note=row.note or "",
                created_at=row.created_at,
            )
        )
        if row.entry_type == WalletEntryType.CREDIT_PENDING.value:
            has_pending = True
            if row.unlock_at is not None:
                profit_unlock_at = row.unlock_at
            if row.unlocked_at is not None:
                profit_unlocked_at = row.unlocked_at
                has_unlocked = True
        elif row.entry_type == WalletEntryType.UNLOCK_AVAILABLE.value:
            has_unlocked = True
            profit_unlocked_at = row.unlocked_at or row.created_at
        elif row.entry_type == WalletEntryType.PROFIT_CLAWBACK.value:
            has_clawback = True
        elif row.entry_type == WalletEntryType.DEBIT_RTO.value:
            rto_debit_amount += abs(int(row.amount or 0))

    if has_clawback:
        profit_status: Any = "clawed_back"
    elif rto_debit_amount > 0:
        profit_status = "rto_debited"
    elif has_unlocked:
        profit_status = "unlocked"
    elif has_pending:
        profit_status = "pending"
    else:
        profit_status = "none"

    return detail.model_copy(
        update={
            "profit_unlock_at": profit_unlock_at,
            "profit_unlocked_at": profit_unlocked_at,
            "profit_status": profit_status,
            "rto_debit_amount": rto_debit_amount,
            "wallet_entries": entries,
            "tracking": _build_tracking_response(order, shipment),
        }
    )


async def get_order_tracking(
    db: AsyncSession, user: User, order_number: str
) -> DropshipOrderTrackingResponse:
    order = (
        await db.execute(
            select(Order).where(
                _match_order_ref_clause(order_number), Order.dropshipper_id == user.id
            )
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    shipment = (
        await db.execute(
            select(CourierShipment)
            .where(CourierShipment.order_id == order.id)
            .order_by(CourierShipment.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    return _build_tracking_response(order, shipment)


_FRAUD_REFRESH_MEM: dict[str, int] = {}


def _reset_fraud_refresh_mem_for_tests() -> None:
    _FRAUD_REFRESH_MEM.clear()


def _consume_fraud_refresh_quota(actor_id: uuid.UUID, max_per_day: int) -> None:
    from app.core.config import settings as app_settings
    from app.core.exceptions import TooManyRequestsError

    today = datetime.now(UTC).strftime("%Y-%m-%d")
    key = f"fraud-refresh:{actor_id}:{today}"
    count: int | None = None
    if app_settings.environment != "test" and app_settings.redis_url.startswith(
        ("redis://", "rediss://", "redis+unix://", "unix://")
    ):
        try:
            import redis

            client = redis.from_url(app_settings.redis_url, socket_connect_timeout=1)
            val = int(client.incr(key))
            if val == 1:
                client.expire(key, 86400)
            count = val
        except Exception:
            count = None
    if count is None:
        count = _FRAUD_REFRESH_MEM.get(key, 0) + 1
        _FRAUD_REFRESH_MEM[key] = count
    if count > max_per_day:
        raise TooManyRequestsError(
            f"Daily courier refresh limit ({max_per_day}/day) reached. "
            "Cached results remain available.",
            code="fraud_refresh_limit_exceeded",
        )


async def _enforce_partner_phone_ownership(
    db: AsyncSession,
    actor: User,
    normalized_phone: str,
) -> None:
    """Enforce B-06 own-phone guard when dropship_fraud_check_own_phones_only is enabled."""
    from app.core.config import settings as app_settings
    from app.models.dropshipper_hybrid import DropshipperIncompleteOrder
    from app.services.order_risk_service import normalize_bd_phone_candidates

    if not app_settings.dropship_fraud_check_own_phones_only:
        return
    canonical, variants = normalize_bd_phone_candidates(normalized_phone)
    phone_candidates = list(
        dict.fromkeys([normalized_phone.strip(), *variants, *([canonical] if canonical else [])])
    )
    cleaned_order_phone = func.replace(func.replace(Order.phone, "-", ""), " ", "")
    has_order = await db.scalar(
        select(Order.id)
        .where(
            Order.dropshipper_id == actor.id,
            (Order.phone.in_(phone_candidates)) | (cleaned_order_phone.in_(phone_candidates)),
        )
        .limit(1)
    )
    has_incomplete = (
        None
        if has_order is not None
        else await db.scalar(
            select(DropshipperIncompleteOrder.id)
            .where(
                DropshipperIncompleteOrder.dropshipper_id == actor.id,
                DropshipperIncompleteOrder.phone.in_(phone_candidates),
            )
            .limit(1)
        )
    )
    if has_order is None and has_incomplete is None:
        raise PermissionDeniedError(
            "You can only run fraud checks for phones from your own orders or checkouts.",
            code="fraud_check_phone_not_owned",
            message_bn="আপনি শুধুমাত্র আপনার নিজের অর্ডার বা চেকআউটের ফোন নম্বর যাচাই করতে পারবেন।",
        )


async def fraud_check(
    db: AsyncSession,
    phone: str,
    *,
    refresh: bool = False,
    actor: User | None = None,
) -> CourierCheck:
    from app.core.config import settings as app_settings

    normalized = phone.strip()
    try:
        normalized = normalize_bd_phone(normalized)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc

    if actor is not None:
        await _enforce_partner_phone_ownership(db, actor, normalized)

    if refresh and actor is not None:
        _consume_fraud_refresh_quota(actor.id, app_settings.dropship_fraud_refresh_per_day)

    if refresh:
        return await courier_service.refresh_courier_check(db, normalized)
    return await courier_service.read_courier_check(db, normalized)
