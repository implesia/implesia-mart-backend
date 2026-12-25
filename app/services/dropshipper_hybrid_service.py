"""Phase 38 hybrid dropshipping service: external products, incomplete orders & ad spend."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timedelta

from fastapi import BackgroundTasks, UploadFile
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.models.dropshipper_hybrid import (
    DropshipperAdSpend,
    DropshipperExternalProduct,
    DropshipperIncompleteOrder,
    IncompleteOrderStatus,
)
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    WalletEntryType,
)
from app.models.order import (
    ActivityAction,
    Order,
    OrderItem,
    OrderOrigin,
    OrderSource,
    OrderStatus,
)
from app.models.product import Product, ProductVariant
from app.models.user import User
from app.schemas.customer import normalize_bd_phone
from app.schemas.dropshipper_hybrid import (
    AdminPartner360Overview,
    AdminPartnerTopProduct,
    AdSpendCreateRequest,
    AdSpendListResponse,
    AdSpendRead,
    DropshipOfflineOrderCreateRequest,
    DropshipperAnalyticsOverview,
    DropshipperIncompleteOrderListResponse,
    DropshipperIncompleteOrderRead,
    DropshipperIncompleteOrderUpdate,
    DropshipSelfOrderStatusUpdate,
    ExternalProductCreate,
    ExternalProductListResponse,
    ExternalProductRead,
    ExternalProductUpdate,
    PublicIncompleteCheckoutRequest,
    PublicIncompleteCheckoutResponse,
)
from app.schemas.dropshipping import (
    DropshipOrderCreateRequest,
    DropshipOrderDetail,
    DropshipOrderItemInput,
)
from app.services import (
    delivery_service,
    dropship_order_service,
    dropshipper_store_service,
    image_storage,
    order_service,
)

_SLUG_CLEAN = re.compile(r"[^a-z0-9]+")


def _slugify(value: str) -> str:
    slug = _SLUG_CLEAN.sub("-", value.strip().lower()).strip("-")
    return slug[:200] or f"item-{uuid.uuid4().hex[:8]}"


def _to_external_read(
    row: DropshipperExternalProduct, *, hidden_over_plan_limit: bool = False
) -> ExternalProductRead:
    from app.schemas.dropshipper_hybrid import sanitize_external_variants_for_read, strip_html_tags

    return ExternalProductRead(
        id=row.id,
        dropshipper_id=row.dropshipper_id,
        store_id=row.store_id,
        title=row.title,
        slug=row.slug,
        description=strip_html_tags(row.description or ""),
        price=row.price,
        compare_at_price=row.compare_at_price,
        cost_price=row.cost_price,
        stock=row.stock,
        weight_grams=row.weight_grams,
        sku=row.sku,
        image_urls=list(row.image_urls or []),
        variants_json=sanitize_external_variants_for_read(row.variants_json),
        is_featured=row.is_featured,
        is_active=row.is_active,
        hidden_over_plan_limit=hidden_over_plan_limit,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _ensure_partner_store(db: AsyncSession, user: User) -> DropshipperStore:
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is not None:
        return store
    await dropshipper_store_service.get_my_store(db, user)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None:
        raise NotFoundError("Storefront not found")
    return store


# ---------------------------------------------------------------------------
# External Products CRUD (Strictly tenant-isolated by user.id)
# ---------------------------------------------------------------------------


async def list_external_products(
    db: AsyncSession,
    user: User,
    *,
    q: str | None = None,
    active_only: bool = False,
    page: int = 1,
    limit: int = 100,
) -> ExternalProductListResponse:
    from app.services import dropship_subscription_service

    safe_page = max(1, int(page))
    safe_limit = max(1, min(200, int(limit)))

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    max_ext = eff.plan.max_external_products
    visible_active_ids: set[uuid.UUID] | None = None
    if max_ext is not None:
        allowed_rows = (
            await db.scalars(
                select(DropshipperExternalProduct.id)
                .where(
                    DropshipperExternalProduct.dropshipper_id == user.id,
                    DropshipperExternalProduct.is_active.is_(True),
                )
                .order_by(
                    DropshipperExternalProduct.created_at.desc(),
                    DropshipperExternalProduct.id.desc(),
                )
                .limit(max(0, max_ext))
            )
        ).all()
        visible_active_ids = set(allowed_rows)

    conds = [DropshipperExternalProduct.dropshipper_id == user.id]
    if active_only:
        conds.append(DropshipperExternalProduct.is_active.is_(True))
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        conds.append(func.lower(DropshipperExternalProduct.title).like(term))

    total = int(
        await db.scalar(select(func.count(DropshipperExternalProduct.id)).where(*conds)) or 0
    )
    rows = list(
        (
            await db.scalars(
                select(DropshipperExternalProduct)
                .where(*conds)
                .order_by(
                    DropshipperExternalProduct.is_featured.desc(),
                    DropshipperExternalProduct.created_at.desc(),
                    DropshipperExternalProduct.id.desc(),
                )
                .offset((safe_page - 1) * safe_limit)
                .limit(safe_limit)
            )
        ).all()
    )
    return ExternalProductListResponse(
        items=[
            _to_external_read(
                r,
                hidden_over_plan_limit=(
                    visible_active_ids is not None
                    and r.is_active
                    and r.id not in visible_active_ids
                ),
            )
            for r in rows
        ],
        total=total,
        page=safe_page,
        limit=safe_limit,
    )


async def get_external_product(
    db: AsyncSession,
    user: User,
    product_id: uuid.UUID,
) -> ExternalProductRead:
    """Fetch a single partner-owned external product by ID (A3 — works past page 1)."""
    from app.services import dropship_subscription_service

    row = await db.scalar(
        select(DropshipperExternalProduct).where(
            DropshipperExternalProduct.id == product_id,
            DropshipperExternalProduct.dropshipper_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("External product not found")
    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    max_ext = eff.plan.max_external_products
    hidden = False
    if max_ext is not None and row.is_active:
        allowed_rows = (
            await db.scalars(
                select(DropshipperExternalProduct.id)
                .where(
                    DropshipperExternalProduct.dropshipper_id == user.id,
                    DropshipperExternalProduct.is_active.is_(True),
                )
                .order_by(
                    DropshipperExternalProduct.created_at.desc(),
                    DropshipperExternalProduct.id.desc(),
                )
                .limit(max(0, max_ext))
            )
        ).all()
        hidden = row.id not in set(allowed_rows)
    return _to_external_read(row, hidden_over_plan_limit=hidden)


async def create_external_product(
    db: AsyncSession,
    user: User,
    payload: ExternalProductCreate,
) -> ExternalProductRead:
    from app.core.exceptions import PlanLimitError
    from app.services import dropship_subscription_service

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    store = await _ensure_partner_store(db, user)
    # A-04: Lock profile after plan/store commits so FOR UPDATE holds until insert commits.
    await dropship_subscription_service._lock_profile(db, user.id)
    max_ext = eff.plan.max_external_products
    if max_ext is not None:
        current_ext_count = int(
            await db.scalar(
                select(func.count(DropshipperExternalProduct.id)).where(
                    DropshipperExternalProduct.dropshipper_id == user.id
                )
            )
            or 0
        )
        if current_ext_count >= max_ext:
            if max_ext == 0:
                raise PlanLimitError(
                    f"Your {eff.plan.name} plan does not include own external products. "
                    "Upgrade to Growth (up to 15) or Business (up to 100) to add products.",
                    message_bn=(
                        f"আপনার {eff.plan.name} প্ল্যানে নিজস্ব এক্সটার্নাল প্রোডাক্ট যোগ করা যাবে না। "
                        "Growth (সর্বোচ্চ ১৫টি) বা Business (সর্বোচ্চ ১০০টি) প্ল্যানে আপগ্রেড করুন।"
                    ),
                    required_plan="growth",
                    current_plan=eff.plan.slug,
                    limit=0,
                )
            raise PlanLimitError(
                f"Your {eff.plan.name} plan allows up to {max_ext} external products. "
                "Upgrade your plan to add more.",
                message_bn=(
                    f"আপনার {eff.plan.name} প্ল্যানে সর্বোচ্চ {max_ext}টি নিজস্ব প্রোডাক্ট যোগ করা যাবে। "
                    "আরও যোগ করতে প্ল্যান আপগ্রেড করুন।"
                ),
                required_plan="growth" if eff.plan.slug == "starter" else "business",
                current_plan=eff.plan.slug,
                limit=max_ext,
            )

    base_slug = _slugify(payload.slug or payload.title)
    slug = base_slug
    suffix = 1
    while (
        await db.scalar(
            select(DropshipperExternalProduct.id).where(
                DropshipperExternalProduct.store_id == store.id,
                DropshipperExternalProduct.slug == slug,
            )
        )
        is not None
    ):
        suffix += 1
        slug = f"{base_slug[:200]}-{suffix}"

    row = DropshipperExternalProduct(
        dropshipper_id=user.id,
        store_id=store.id,
        title=payload.title,
        slug=slug,
        description=payload.description,
        price=payload.price,
        compare_at_price=payload.compare_at_price,
        cost_price=payload.cost_price,
        stock=payload.stock,
        weight_grams=payload.weight_grams,
        sku=payload.sku,
        image_urls=payload.image_urls,
        variants_json=[v.model_dump() for v in payload.variants_json],
        is_featured=payload.is_featured,
        is_active=payload.is_active,
    )
    db.add(row)
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(
        db, store_id=store.id, slug=store.slug, product_slugs=(row.slug,)
    )
    await db.commit()
    await db.refresh(row)
    return _to_external_read(row)


async def update_external_product(
    db: AsyncSession,
    user: User,
    product_id: uuid.UUID,
    payload: ExternalProductUpdate,
) -> ExternalProductRead:
    row = await db.scalar(
        select(DropshipperExternalProduct).where(
            DropshipperExternalProduct.id == product_id,
            DropshipperExternalProduct.dropshipper_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("External product not found")

    if payload.slug is not None and payload.slug.strip():
        new_slug = _slugify(payload.slug)
        clash = await db.scalar(
            select(DropshipperExternalProduct.id).where(
                DropshipperExternalProduct.store_id == row.store_id,
                DropshipperExternalProduct.slug == new_slug,
                DropshipperExternalProduct.id != row.id,
            )
        )
        if clash is not None:
            raise ConflictError("Another product in your store already uses this slug")
        row.slug = new_slug

    for field in (
        "title",
        "description",
        "price",
        "compare_at_price",
        "cost_price",
        "stock",
        "weight_grams",
        "sku",
        "image_urls",
        "variants_json",
        "is_featured",
        "is_active",
    ):
        val = getattr(payload, field)
        if val is not None:
            if field == "variants_json":
                val = [v.model_dump() for v in val]
            setattr(row, field, val)

    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=row.store_id)
    await db.commit()
    await db.refresh(row)
    return _to_external_read(row)


async def delete_external_product(
    db: AsyncSession,
    user: User,
    product_id: uuid.UUID,
) -> None:
    row = await db.scalar(
        select(DropshipperExternalProduct).where(
            DropshipperExternalProduct.id == product_id,
            DropshipperExternalProduct.dropshipper_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("External product not found")
    store_id = row.store_id
    await db.delete(row)
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store_id)
    await db.commit()


async def _require_approved_profile(db: AsyncSession, user: User) -> DropshipperProfile:
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        raise UnprocessableError("Approved dropshipper profile required")
    return profile


async def upload_external_product_image(file: UploadFile) -> str:
    data = await image_storage.read_image(file)
    return image_storage.store_image(data, folder="dropshippers")


# ---------------------------------------------------------------------------
# Self-Fulfilled Partner Order Helper (External Products)
# ---------------------------------------------------------------------------


async def create_partner_external_order(
    db: AsyncSession,
    *,
    owner: User,
    profile: DropshipperProfile,
    items: list[tuple[DropshipperExternalProduct, int, int | None]],
    customer_name: str,
    phone: str,
    district: str,
    area: str,
    address: str,
    note: str = "",
    delivery_zone: str | None = None,
    shipping_override: int | None = None,
    origin: str = OrderOrigin.ONLINE.value,
) -> Order:
    """Create a partner-fulfilled order for external products without touching Implesia stock."""
    if not items:
        raise UnprocessableError("At least one external product is required")

    subtotal = 0
    total_cost = 0
    total_weight = 0
    order_items: list[OrderItem] = []

    for ext, qty, price_override in items:
        # B-13: Atomic conditional stock decrement prevents oversell under concurrent orders.
        dec_res = await db.execute(
            update(DropshipperExternalProduct)
            .where(
                DropshipperExternalProduct.id == ext.id,
                DropshipperExternalProduct.stock >= qty,
            )
            .values(stock=DropshipperExternalProduct.stock - qty)
        )
        if getattr(dec_res, "rowcount", 0) != 1:
            raise ConflictError(
                f"Insufficient stock for '{ext.title}'.",
                code="out_of_stock",
                message_bn=f"'{ext.title}' পর্যাপ্ত স্টকে নেই।",
            )
        unit_price = price_override if price_override is not None else ext.price
        line_total = unit_price * qty
        subtotal += line_total
        total_cost += (ext.cost_price or 0) * qty
        total_weight += (ext.weight_grams or 500) * qty

        first_image = (ext.image_urls or [""])[0] if ext.image_urls else ""
        order_items.append(
            OrderItem(
                product_id=None,
                variant_id=None,
                sku=ext.sku or "",
                title=ext.title,
                slug=ext.slug[:160],
                image_src=first_image,
                unit_price=unit_price,
                quantity=qty,
                line_total=line_total,
                unit_cost=ext.cost_price,
                unit_weight_grams=ext.weight_grams or 500,
                selection=[{"name": "source", "label": "external"}],
            )
        )

    zone = delivery_zone or ("inside" if district.strip().lower() == "dhaka" else "outside")
    if shipping_override is not None:
        shipping = shipping_override
    else:
        rates = await delivery_service.fees(db)
        breakdown = delivery_service.calculate_weight_shipping(zone, total_weight, rates)
        shipping = breakdown.total_fee

    order_number = await order_service._number(db)
    profit_estimate = max(subtotal - total_cost, 0)
    order = Order(
        number=order_number,
        user_id=None,
        origin=origin,
        source=OrderSource.DIRECT.value,
        status=OrderStatus.NEW.value,
        customer_name=customer_name,
        phone=normalize_bd_phone(phone) or phone.strip(),
        email="",
        district=district.strip() or delivery_service.default_district_for_zone(zone),
        area=area.strip(),
        address=address,
        notes=note,
        delivery_zone=zone,
        total_weight_grams=total_weight,
        subtotal=subtotal,
        shipping=shipping,
        total=subtotal + shipping,
        payment_method="cod",
        advance_amount=0,
        due_amount=subtotal + shipping,
        inventory_held=False,
        dropshipper_id=owner.id,
        dropship_wholesale_total=0,
        dropship_platform_fee=0,
        dropship_profit_amount=profit_estimate,
        white_label_shop_name=profile.shop_name,
        white_label_shop_phone=profile.shop_phone,
        white_label_logo_url=profile.shop_logo_url,
        fulfillment_owner="partner",
        partner_fulfillment_status="self_fulfilled",
    )
    order.items = order_items
    db.add(order)
    await db.flush()
    order_service.log_activity(
        db,
        order.id,
        owner.id,
        ActivityAction.CREATED.value,
        f"Partner self-fulfilled order created ({profile.shop_name})",
        {"fulfillment_owner": "partner"},
    )
    await db.commit()
    loaded = (
        await db.execute(
            select(Order).options(selectinload(Order.items)).where(Order.id == order.id)
        )
    ).scalar_one()
    return loaded


# ---------------------------------------------------------------------------
# 1-Click "Confirm & Send to Implesia" + Offline Orders + Self Status
# ---------------------------------------------------------------------------


async def send_order_to_implesia(
    db: AsyncSession,
    user: User,
    order_number: str,
    background: BackgroundTasks | None = None,
) -> DropshipOrderDetail:
    from app.services import dropship_routing_service, inventory_service, pricing_service

    order = (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(
                Order.number == order_number.strip().upper(),
                Order.dropshipper_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    if (order.fulfillment_owner or "implesia") != "implesia":
        raise UnprocessableError("Self-fulfilled external orders cannot be sent to Implesia")

    if order.partner_fulfillment_status == "sent_to_implesia":
        held = await dropship_routing_service.is_order_held_for_admin_review(db, order.id)
        return dropship_order_service._order_to_detail(order, needs_admin_review=held)

    if order.status in (OrderStatus.CANCELLED.value, OrderStatus.RETURNED.value):
        raise UnprocessableError("Cancelled or returned orders cannot be sent to Implesia")

    profile = await _require_approved_profile(db, user)
    await dropship_routing_service.require_forward_guards(
        db,
        profile=profile,
        order=order,
        exclude_order_id=order.id,
    )
    from app.services import order_risk_service

    await order_risk_service.enforce_high_risk_advance_policy(db, order)

    # If inventory was not held when the order was initially parked as pending_partner, claim it now
    if not order.inventory_held:
        inventory_service.clear_pending_sales(db)
        rules = await pricing_service.store_rules(db)
        for item in order.items:
            if item.product_id is None:
                continue
            prod = await db.get(Product, item.product_id)
            if prod is None:
                raise UnprocessableError(
                    f"Insufficient stock for {item.title}.",
                    code="insufficient_stock",
                )
            variant = await db.get(ProductVariant, item.variant_id) if item.variant_id else None
            await order_service._claim(
                db,
                prod,
                variant,
                int(item.quantity),
                rules,
                enforce_limits=False,
            )
        order.inventory_held = True
        inventory_service.attach_pending_sales(db, order.id)

    now = datetime.now(UTC)
    order.partner_fulfillment_status = "sent_to_implesia"
    order.sent_to_implesia_at = now
    order.forwarded_source = "partner"
    status_changed = order.status == OrderStatus.NEW.value
    if status_changed:
        order.status = OrderStatus.CONFIRMED.value
    order_service.log_activity(
        db,
        order.id,
        user.id,
        ActivityAction.STATUS_CHANGED.value,
        f"Partner confirmed and sent order to Implesia ({profile.shop_name})",
        {
            "partner_fulfillment_status": "sent_to_implesia",
            "forwarded_by": "partner",
            "forwarded_at": now.isoformat(),
        },
    )
    order_id = order.id
    await db.commit()
    reloaded = (
        await db.execute(
            select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
        )
    ).scalar_one()

    if status_changed:
        from app.services.realtime_hub import STAFF_ORDERS_CHANNEL, realtime_hub, user_channel

        event_payload = {
            "order_id": str(reloaded.id),
            "order_number": reloaded.number,
            "status": reloaded.status,
            "source": "partner_confirm",
        }
        await realtime_hub.publish(
            STAFF_ORDERS_CHANNEL,
            "order.status_changed",
            event_payload,
        )
        if reloaded.user_id is not None:
            await realtime_hub.publish(
                user_channel(reloaded.user_id),
                "order.status_changed",
                event_payload,
            )

    await dropship_routing_service.notify_implesia_dropship_order(
        db,
        background,
        reloaded,
        source="partner",
    )

    held = await dropship_routing_service.is_order_held_for_admin_review(db, reloaded.id)
    return dropship_order_service._order_to_detail(reloaded, needs_admin_review=held)


async def create_offline_order(
    db: AsyncSession,
    user: User,
    payload: DropshipOfflineOrderCreateRequest,
    *,
    idempotency_key: str,
    background: BackgroundTasks | None = None,
) -> DropshipOrderDetail:
    from app.core.exceptions import PermissionDeniedError, PlanLimitError
    from app.services import dropship_expiry_service, dropship_subscription_service

    partner_user_id = user.id
    on_hold, _ = await dropship_expiry_service.is_partner_on_order_hold(db, partner_user_id)
    if on_hold:
        raise PermissionDeniedError(
            "New orders are temporarily paused because your subscription expired past the grace "
            "period. Renew your plan on the Billing page to resume.",
            code="partner_orders_on_hold",
        )

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    profile = await _require_approved_profile(db, user)
    # A-04: Lock profile after plan resolution so FOR UPDATE holds until insert commits.
    await dropship_subscription_service._lock_profile(db, user.id)
    max_off = eff.plan.max_monthly_offline_orders
    if max_off is not None:
        month_start = dropship_subscription_service._dhaka_month_start_utc()
        current_off_count = int(
            await db.scalar(
                select(func.count(Order.id)).where(
                    Order.dropshipper_id == user.id,
                    Order.origin == OrderOrigin.OFFLINE.value,
                    Order.created_at >= month_start,
                )
            )
            or 0
        )
        if current_off_count >= max_off:
            raise PlanLimitError(
                f"Your {eff.plan.name} plan allows up to {max_off} offline orders per month. "
                "Upgrade your plan for unlimited offline orders.",
                message_bn=(
                    f"আপনার {eff.plan.name} প্ল্যানে মাসে সর্বোচ্চ {max_off}টি অফলাইন অর্ডার করা যাবে। "
                    "আনলিমিটেড অফলাইন অর্ডারের জন্য প্ল্যান আপগ্রেড করুন।"
                ),
                required_plan="growth",
                current_plan=eff.plan.slug,
                limit=max_off,
            )
    implesia_items = [it for it in payload.items if it.source_type == "implesia"]
    external_items = [it for it in payload.items if it.source_type == "external"]

    if implesia_items and external_items:
        raise UnprocessableError(
            "Offline orders cannot mix Implesia and External products in one request; "
            "create them separately."
        )

    if external_items:
        ext_ids = list({it.product_id for it in external_items})
        rows = (
            await db.scalars(
                select(DropshipperExternalProduct).where(
                    DropshipperExternalProduct.dropshipper_id == user.id,
                    DropshipperExternalProduct.id.in_(ext_ids),
                )
            )
        ).all()
        by_id = {r.id: r for r in rows}
        pairs: list[tuple[DropshipperExternalProduct, int, int | None]] = []
        for it in external_items:
            ext = by_id.get(it.product_id)
            if ext is None:
                raise NotFoundError("External product not found")
            pairs.append((ext, it.quantity, it.selling_price))
        order = await create_partner_external_order(
            db,
            owner=user,
            profile=profile,
            items=pairs,
            customer_name=payload.customer_name,
            phone=payload.phone,
            district=payload.district,
            area=payload.area,
            address=payload.address,
            note=payload.note,
            delivery_zone=payload.delivery_zone,
            shipping_override=payload.shipping_override,
            origin=OrderOrigin.OFFLINE.value,
        )
        store_id = await db.scalar(
            select(DropshipperStore.id).where(DropshipperStore.dropshipper_id == partner_user_id)
        )
        if store_id is not None:
            await mark_incomplete_converted(
                db,
                store_id=store_id,
                phone=payload.phone,
                order_number=order.number,
                incomplete_order_id=payload.incomplete_order_id,
            )
        return dropship_order_service._order_to_detail(order)

    # Implesia offline order
    ds_items: list[DropshipOrderItemInput] = []
    for it in implesia_items:
        if it.selling_price is None:
            prod = await db.get(Product, it.product_id)
            if prod is None or prod.dropship_price is None:
                raise UnprocessableError("Product is not available for dropshipping")
            selling_price = prod.price
        else:
            selling_price = it.selling_price
        ds_items.append(
            DropshipOrderItemInput(
                product_id=it.product_id,
                variant_id=it.variant_id,
                quantity=it.quantity,
                selling_price=selling_price,
            )
        )

    created, _replayed, _held = await dropship_order_service.create_order_with_meta(
        db,
        user,
        DropshipOrderCreateRequest(
            items=ds_items,
            customer_name=payload.customer_name,
            phone=payload.phone,
            district=payload.district,
            area=payload.area,
            address=payload.address,
            delivery_zone=payload.delivery_zone,
            note=payload.note,
        ),
        idempotency_key=idempotency_key,
        background=background,
        notify_implesia=payload.send_to_implesia_now,
        skip_forward_guards=not payload.send_to_implesia_now,
        initial_partner_fulfillment_status=(
            "sent_to_implesia" if payload.send_to_implesia_now else "pending_partner"
        ),
        initial_forwarded_source="partner" if payload.send_to_implesia_now else None,
        routing_source="offline",
        order_origin=OrderOrigin.OFFLINE.value,
    )
    store_id = await db.scalar(
        select(DropshipperStore.id).where(DropshipperStore.dropshipper_id == partner_user_id)
    )
    if store_id is not None:
        await mark_incomplete_converted(
            db,
            store_id=store_id,
            phone=payload.phone,
            order_number=created.number,
            incomplete_order_id=payload.incomplete_order_id,
        )
    return created


async def update_self_fulfilled_order_status(
    db: AsyncSession,
    user: User,
    order_number: str,
    payload: DropshipSelfOrderStatusUpdate,
) -> DropshipOrderDetail:
    order = (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(
                Order.number == order_number.strip().upper(),
                Order.dropshipper_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")

    if order.fulfillment_owner != "partner":
        raise UnprocessableError(
            "Status can only be updated directly for partner self-fulfilled orders"
        )

    old_status = order.status
    order.status = payload.status
    now = datetime.now(UTC)
    if payload.status == OrderStatus.DELIVERED.value and order.delivered_at is None:
        order.delivered_at = now
    elif payload.status == OrderStatus.RETURNED.value and order.returned_at is None:
        order.returned_at = now

    order_service.log_activity(
        db,
        order.id,
        user.id,
        ActivityAction.STATUS_CHANGED.value,
        f"Partner updated self-fulfilled order status: {old_status} -> {payload.status}",
        {"note": payload.note},
    )
    order_id = order.id
    await db.commit()
    reloaded = (
        await db.execute(
            select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
        )
    ).scalar_one()
    if payload.status != old_status:
        from app.services.realtime_hub import STAFF_ORDERS_CHANNEL, realtime_hub, user_channel

        event_payload = {
            "order_id": str(reloaded.id),
            "order_number": reloaded.number,
            "status": reloaded.status,
            "source": "partner_self_fulfilled",
        }
        await realtime_hub.publish(
            STAFF_ORDERS_CHANNEL,
            "order.status_changed",
            event_payload,
        )
        if reloaded.user_id is not None:
            await realtime_hub.publish(
                user_channel(reloaded.user_id),
                "order.status_changed",
                event_payload,
            )
    return dropship_order_service._order_to_detail(reloaded)


# ---------------------------------------------------------------------------
# Incomplete Checkout Capture & Recovery
# ---------------------------------------------------------------------------


async def upsert_public_incomplete_checkout(
    db: AsyncSession,
    slug: str,
    payload: PublicIncompleteCheckoutRequest,
) -> PublicIncompleteCheckoutResponse:
    store = await db.scalar(
        select(DropshipperStore)
        .join(DropshipperProfile, DropshipperProfile.id == DropshipperStore.profile_id)
        .where(
            DropshipperStore.slug == slug.strip().lower(),
            DropshipperStore.is_published.is_(True),
            DropshipperProfile.status == DropshipperStatus.APPROVED.value,
        )
    )
    if store is None:
        raise NotFoundError("Storefront not found")

    try:
        phone = normalize_bd_phone(payload.phone)
    except ValueError as exc:
        raise UnprocessableError(
            "Please enter a valid 11-digit Bangladesh mobile number (01XXXXXXXXX).",
            code="invalid_phone",
        ) from exc
    if not re.fullmatch(r"01[3-9]\d{8}", phone):
        raise UnprocessableError(
            "Please enter a valid 11-digit Bangladesh mobile number (01XXXXXXXXX).",
            code="invalid_phone",
        )
    cutoff = datetime.now(UTC) - timedelta(hours=24)

    existing = await db.scalar(
        select(DropshipperIncompleteOrder)
        .where(
            DropshipperIncompleteOrder.store_id == store.id,
            DropshipperIncompleteOrder.phone == phone,
            DropshipperIncompleteOrder.status == IncompleteOrderStatus.OPEN.value,
            DropshipperIncompleteOrder.created_at >= cutoff,
        )
        .order_by(DropshipperIncompleteOrder.created_at.desc())
    )
    if existing is not None:
        if payload.customer_name:
            existing.customer_name = payload.customer_name
        if payload.district:
            existing.district = payload.district
        if payload.area:
            existing.area = payload.area
        if payload.address:
            existing.address = payload.address
        if payload.items:
            existing.items_json = payload.items
        if payload.estimated_total > 0:
            existing.estimated_total = payload.estimated_total
        if payload.source_path:
            existing.source_path = payload.source_path
        await db.commit()
        return PublicIncompleteCheckoutResponse(id=existing.id, status=existing.status)

    row = DropshipperIncompleteOrder(
        store_id=store.id,
        dropshipper_id=store.dropshipper_id,
        customer_name=payload.customer_name,
        phone=phone,
        district=payload.district,
        area=payload.area,
        address=payload.address,
        items_json=payload.items,
        estimated_total=payload.estimated_total,
        source_path=payload.source_path,
        status=IncompleteOrderStatus.OPEN.value,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)

    # Task 3 + B-07: alert only if plan allows it, batched max 1 per store per 10 min.
    from app.core.config import settings as app_settings
    from app.models.notification import CustomerNotification
    from app.services import dropship_notification_service, dropship_subscription_service

    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    if plan_feats.allow_incomplete_recovery:
        cooldown_secs = app_settings.dropship_incomplete_notify_cooldown_seconds
        cooldown_cutoff = datetime.now(UTC) - timedelta(seconds=cooldown_secs)
        recent_notif = (
            await db.scalar(
                select(CustomerNotification.id)
                .where(
                    CustomerNotification.user_id == store.dropshipper_id,
                    CustomerNotification.type == "dropshipper_incomplete",
                    CustomerNotification.created_at >= cooldown_cutoff,
                )
                .limit(1)
            )
            if cooldown_secs > 0
            else None
        )
        if recent_notif is None:
            recent_count = int(
                await db.scalar(
                    select(func.count(DropshipperIncompleteOrder.id)).where(
                        DropshipperIncompleteOrder.store_id == store.id,
                        DropshipperIncompleteOrder.status == IncompleteOrderStatus.OPEN.value,
                        DropshipperIncompleteOrder.created_at >= cooldown_cutoff,
                    )
                )
                or 1
            )
            profile = await db.scalar(
                select(DropshipperProfile).where(DropshipperProfile.user_id == store.dropshipper_id)
            )
            cust_label = row.customer_name or row.phone
            title = (
                f"Incomplete checkout captured: {cust_label}"
                if recent_count <= 1
                else f"{recent_count} incomplete checkouts captured in your store"
            )
            await dropship_notification_service.notify_partner_event(
                db,
                profile=profile,
                user_id=store.dropshipper_id,
                category="incomplete_checkouts",
                title=title,
                message=(
                    f"{cust_label} ({row.phone}) started checkout (~৳{int(row.estimated_total)}) "
                    "on your storefront without completing the order."
                ),
                title_bn=f"অসম্পূর্ণ চেকআউট: {cust_label}",
                message_bn=(
                    f"{cust_label} ({row.phone}) আপনার স্টোরফ্রন্টে (~৳{int(row.estimated_total)}) "
                    "চেকআউট শুরু করে অর্ডার সম্পন্ন করেননি।"
                ),
                notif_type="dropshipper_incomplete",
                url="/dropshipper/orders/incomplete",
                commit=True,
            )
    return PublicIncompleteCheckoutResponse(id=row.id, status=row.status)


async def mark_incomplete_converted(
    db: AsyncSession,
    *,
    store_id: uuid.UUID,
    phone: str,
    order_number: str,
    incomplete_order_id: uuid.UUID | None = None,
    window_days: int | None = None,
) -> int:
    """Idempotently mark matching open/contacted incomplete records as converted.

    Matches by explicit ``incomplete_order_id`` (if owned by ``store_id``) and/or by
    ``(store_id, normalized_phone)`` within ``window_days`` (default from config: 7d).
    Already-converted records are left untouched.
    """
    from app.core.config import settings as app_settings

    days = (
        app_settings.dropship_incomplete_recovery_window_days
        if window_days is None
        else window_days
    )
    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(days)))
    norm = normalize_bd_phone(phone) or phone.strip()
    active_statuses = (
        IncompleteOrderStatus.OPEN.value,
        IncompleteOrderStatus.CONTACTED.value,
    )

    by_id: dict[uuid.UUID, DropshipperIncompleteOrder] = {}
    if incomplete_order_id is not None:
        explicit = await db.scalar(
            select(DropshipperIncompleteOrder).where(
                DropshipperIncompleteOrder.id == incomplete_order_id,
                DropshipperIncompleteOrder.store_id == store_id,
                DropshipperIncompleteOrder.status.in_(active_statuses),
            )
        )
        if explicit is not None:
            by_id[explicit.id] = explicit

    phone_rows = (
        await db.scalars(
            select(DropshipperIncompleteOrder).where(
                DropshipperIncompleteOrder.store_id == store_id,
                DropshipperIncompleteOrder.phone == norm,
                DropshipperIncompleteOrder.status.in_(active_statuses),
                DropshipperIncompleteOrder.updated_at >= cutoff,
            )
        )
    ).all()
    for r in phone_rows:
        by_id[r.id] = r

    if not by_id:
        return 0
    for r in by_id.values():
        r.status = IncompleteOrderStatus.CONVERTED.value
        if not r.converted_order_number:
            r.converted_order_number = order_number
    await db.commit()
    return len(by_id)


def _incomplete_to_read(r: DropshipperIncompleteOrder) -> DropshipperIncompleteOrderRead:
    return DropshipperIncompleteOrderRead(
        id=r.id,
        store_id=r.store_id,
        customer_name=r.customer_name,
        phone=r.phone,
        district=r.district,
        area=r.area,
        address=r.address,
        items_json=list(r.items_json or []),
        estimated_total=r.estimated_total,
        source_path=r.source_path,
        status=r.status,
        converted_order_number=r.converted_order_number,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


async def get_incomplete_order(
    db: AsyncSession,
    user: User,
    record_id: uuid.UUID,
) -> DropshipperIncompleteOrderRead:
    from app.core.exceptions import PlanLimitError
    from app.services import dropship_subscription_service

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    if not eff.plan.allow_incomplete_recovery:
        raise PlanLimitError(
            f"Incomplete Checkout Recovery requires the Growth or Business plan "
            f"(current plan: {eff.plan.name}).",
            message_bn=("অসম্পূর্ণ চেকআউট রিকভারি ব্যবহার করতে Growth বা Business প্ল্যানে আপগ্রেড করুন।"),
            required_plan="growth",
            current_plan=eff.plan.slug,
            limit=None,
        )
    row = await db.scalar(
        select(DropshipperIncompleteOrder).where(
            DropshipperIncompleteOrder.id == record_id,
            DropshipperIncompleteOrder.dropshipper_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("Incomplete checkout record not found")
    return _incomplete_to_read(row)


async def list_incomplete_orders(
    db: AsyncSession,
    user: User,
    *,
    status_filter: str | None = None,
    q: str | None = None,
    limit: int = 200,
) -> DropshipperIncompleteOrderListResponse:
    from app.core.exceptions import PlanLimitError
    from app.services import dropship_subscription_service

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    if not eff.plan.allow_incomplete_recovery:
        raise PlanLimitError(
            f"Incomplete Checkout Recovery requires the Growth or Business plan "
            f"(current plan: {eff.plan.name}).",
            message_bn=("অসম্পূর্ণ চেকআউট রিকভারি ব্যবহার করতে Growth বা Business প্ল্যানে আপগ্রেড করুন।"),
            required_plan="growth",
            current_plan=eff.plan.slug,
            limit=None,
        )

    conds = [DropshipperIncompleteOrder.dropshipper_id == user.id]
    if status_filter:
        conds.append(DropshipperIncompleteOrder.status == status_filter)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        conds.append(
            func.lower(DropshipperIncompleteOrder.customer_name).like(term)
            | func.lower(DropshipperIncompleteOrder.phone).like(term)
            | func.lower(DropshipperIncompleteOrder.district).like(term)
            | func.lower(DropshipperIncompleteOrder.area).like(term)
        )

    total = int(
        await db.scalar(select(func.count(DropshipperIncompleteOrder.id)).where(*conds)) or 0
    )
    rows = list(
        (
            await db.scalars(
                select(DropshipperIncompleteOrder)
                .where(*conds)
                .order_by(DropshipperIncompleteOrder.updated_at.desc())
                .limit(max(1, min(limit, 500)))
            )
        ).all()
    )
    return DropshipperIncompleteOrderListResponse(
        items=[_incomplete_to_read(r) for r in rows],
        total=total,
    )


async def update_incomplete_order(
    db: AsyncSession,
    user: User,
    record_id: uuid.UUID,
    payload: DropshipperIncompleteOrderUpdate,
) -> DropshipperIncompleteOrderRead:
    row = await db.scalar(
        select(DropshipperIncompleteOrder).where(
            DropshipperIncompleteOrder.id == record_id,
            DropshipperIncompleteOrder.dropshipper_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("Incomplete order not found")
    row.status = payload.status
    await db.commit()
    await db.refresh(row)
    return DropshipperIncompleteOrderRead(
        id=row.id,
        store_id=row.store_id,
        customer_name=row.customer_name,
        phone=row.phone,
        district=row.district,
        area=row.area,
        address=row.address,
        items_json=list(row.items_json or []),
        estimated_total=row.estimated_total,
        source_path=row.source_path,
        status=row.status,
        converted_order_number=row.converted_order_number,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


# ---------------------------------------------------------------------------
# Ad Spend & True Net Profit Analytics
# ---------------------------------------------------------------------------


async def list_ad_spends(
    db: AsyncSession,
    user: User,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> AdSpendListResponse:
    stmt = select(DropshipperAdSpend).where(DropshipperAdSpend.dropshipper_id == user.id)
    if date_from is not None:
        stmt = stmt.where(DropshipperAdSpend.spend_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(DropshipperAdSpend.spend_date <= date_to)
    rows = list((await db.scalars(stmt.order_by(DropshipperAdSpend.spend_date.desc()))).all())
    return AdSpendListResponse(
        items=[
            AdSpendRead(
                id=r.id,
                spend_date=r.spend_date,
                platform=r.platform,
                amount_bdt=r.amount_bdt,
                note=r.note,
                created_at=r.created_at,
            )
            for r in rows
        ],
        total_amount_bdt=sum(r.amount_bdt for r in rows),
    )


async def create_ad_spend(
    db: AsyncSession,
    user: User,
    payload: AdSpendCreateRequest,
) -> AdSpendRead:
    from app.core.exceptions import PermissionDeniedError
    from app.services import dropship_subscription_service

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    if not eff.plan.allow_ad_profit_analytics:
        raise PermissionDeniedError(
            "Ad-spend & true net profit analytics require a paid plan. "
            "Upgrade on the Billing page.",
            code="plan_feature_locked",
        )
    row = DropshipperAdSpend(
        dropshipper_id=user.id,
        spend_date=payload.spend_date,
        platform=payload.platform,
        amount_bdt=payload.amount_bdt,
        note=payload.note,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return AdSpendRead(
        id=row.id,
        spend_date=row.spend_date,
        platform=row.platform,
        amount_bdt=row.amount_bdt,
        note=row.note,
        created_at=row.created_at,
    )


async def delete_ad_spend(
    db: AsyncSession,
    user: User,
    spend_id: uuid.UUID,
) -> None:
    from app.core.exceptions import PermissionDeniedError
    from app.services import dropship_subscription_service

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    if not eff.plan.allow_ad_profit_analytics:
        raise PermissionDeniedError(
            "Ad-spend & true net profit analytics require a paid plan. "
            "Upgrade on the Billing page.",
            code="plan_feature_locked",
        )
    row = await db.scalar(
        select(DropshipperAdSpend).where(
            DropshipperAdSpend.id == spend_id,
            DropshipperAdSpend.dropshipper_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("Ad spend record not found")
    await db.delete(row)
    await db.commit()


async def get_partner_analytics_overview(
    db: AsyncSession,
    user: User,
) -> DropshipperAnalyticsOverview:
    orders = list((await db.scalars(select(Order).where(Order.dropshipper_id == user.id))).all())
    implesia_orders = [o for o in orders if (o.fulfillment_owner or "implesia") == "implesia"]
    external_orders = [o for o in orders if o.fulfillment_owner == "partner"]

    delivered = [o for o in orders if o.status == OrderStatus.DELIVERED.value]
    returned = [o for o in orders if o.status == OrderStatus.RETURNED.value]
    pending_partner = [o for o in orders if o.partner_fulfillment_status == "pending_partner"]

    gross_profit = sum(int(o.dropship_profit_amount or 0) for o in delivered)

    rto_rows = (
        await db.scalars(
            select(DropshipperWalletTransaction.amount).where(
                DropshipperWalletTransaction.dropshipper_id == user.id,
                DropshipperWalletTransaction.entry_type == WalletEntryType.DEBIT_RTO.value,
            )
        )
    ).all()
    rto_deductions = sum(abs(int(a)) for a in rto_rows)

    ad_spend_total = int(
        await db.scalar(
            select(func.coalesce(func.sum(DropshipperAdSpend.amount_bdt), 0)).where(
                DropshipperAdSpend.dropshipper_id == user.id
            )
        )
        or 0
    )

    from app.services import dropship_subscription_service

    eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
    if eff.plan.allow_incomplete_recovery:
        incomplete_open = int(
            await db.scalar(
                select(func.count(DropshipperIncompleteOrder.id)).where(
                    DropshipperIncompleteOrder.dropshipper_id == user.id,
                    DropshipperIncompleteOrder.status == IncompleteOrderStatus.OPEN.value,
                )
            )
            or 0
        )
        incomplete_converted = int(
            await db.scalar(
                select(func.count(DropshipperIncompleteOrder.id)).where(
                    DropshipperIncompleteOrder.dropshipper_id == user.id,
                    DropshipperIncompleteOrder.status == IncompleteOrderStatus.CONVERTED.value,
                )
            )
            or 0
        )
    else:
        incomplete_open = 0
        incomplete_converted = 0

    return DropshipperAnalyticsOverview(
        gross_profit_bdt=gross_profit,
        rto_deductions_bdt=rto_deductions,
        ad_spend_bdt=ad_spend_total,
        net_profit_bdt=gross_profit - rto_deductions - ad_spend_total,
        total_orders=len(orders),
        implesia_orders_count=len(implesia_orders),
        external_orders_count=len(external_orders),
        delivered_count=len(delivered),
        returned_count=len(returned),
        pending_partner_count=len(pending_partner),
        incomplete_open_count=incomplete_open,
        incomplete_converted_count=incomplete_converted,
    )


# ---------------------------------------------------------------------------
# Admin 360° Partner Overview
# ---------------------------------------------------------------------------


async def admin_partner_360_overview(
    db: AsyncSession,
    profile_id: uuid.UUID,
) -> AdminPartner360Overview:
    profile = await db.get(DropshipperProfile, profile_id)
    if profile is None:
        raise NotFoundError("Dropshipper partner not found")

    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.profile_id == profile.id)
    )
    orders = list(
        (
            await db.scalars(
                select(Order)
                .options(selectinload(Order.items))
                .where(Order.dropshipper_id == profile.user_id)
            )
        ).all()
    )

    implesia_orders = [o for o in orders if (o.fulfillment_owner or "implesia") == "implesia"]
    external_orders = [o for o in orders if o.fulfillment_owner == "partner"]

    non_cancelled = [
        o
        for o in implesia_orders
        if o.status not in (OrderStatus.CANCELLED.value, OrderStatus.RETURNED.value)
    ]
    wholesale_revenue = sum(int(o.dropship_wholesale_total or 0) for o in non_cancelled)
    partner_profit = sum(
        int(o.dropship_profit_amount or 0)
        for o in orders
        if o.status == OrderStatus.DELIVERED.value
    )

    delivered_count = sum(1 for o in orders if o.status == OrderStatus.DELIVERED.value)
    returned_count = sum(1 for o in orders if o.status == OrderStatus.RETURNED.value)
    denom = delivered_count + returned_count
    rto_rate = round((returned_count / denom) * 100.0, 2) if denom > 0 else 0.0

    # Aggregate top products
    by_title: dict[str, tuple[int, int]] = {}
    for o in orders:
        if o.status == OrderStatus.CANCELLED.value:
            continue
        for item in o.items:
            q_prev, r_prev = by_title.get(item.title, (0, 0))
            by_title[item.title] = (q_prev + item.quantity, r_prev + item.line_total)
    top_products = [
        AdminPartnerTopProduct(title=t, quantity=q, revenue_bdt=rev)
        for t, (q, rev) in sorted(by_title.items(), key=lambda kv: kv[1][0], reverse=True)[:5]
    ]

    return AdminPartner360Overview(
        profile_id=profile.id,
        user_id=profile.user_id,
        shop_name=profile.shop_name,
        shop_slug=profile.shop_slug,
        status=profile.status,
        tier=profile.tier,
        auto_forward_orders=profile.auto_forward_orders,
        store_slug=store.slug if store else None,
        store_url=f"/s/{store.slug}" if store else None,
        store_published=bool(store.is_published) if store else False,
        store_published_at=store.published_at if store else None,
        implesia_orders_count=len(implesia_orders),
        external_orders_count=len(external_orders),
        wholesale_revenue_generated_bdt=wholesale_revenue,
        partner_profit_total_bdt=partner_profit,
        delivered_count=delivered_count,
        returned_count=returned_count,
        rto_rate_percent=rto_rate,
        pending_balance=profile.pending_balance,
        available_balance=profile.available_balance,
        locked_withdrawal_balance=profile.locked_withdrawal_balance,
        total_earned=profile.total_earned,
        total_withdrawn=profile.total_withdrawn,
        top_products=top_products,
    )
