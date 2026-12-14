import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import NotFoundError, UnprocessableError
from app.models.cart import Cart, CartItem
from app.models.product import Product, ProductVariant, StockStatus
from app.models.user import User
from app.schemas.cart import (
    AdminCartItemRead,
    AdminCartList,
    AdminCartMetrics,
    AdminCartQuery,
    AdminCartRead,
    CartItemRead,
    CartOwnerRead,
    CartRead,
    cart_page_count,
)
from app.schemas.product import OptionChoice
from app.services import delivery_service, pricing_service, variant_service
from app.services.product_options import resolve_selection, selection_of
from app.services.product_service import content_of

_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_CART_LOAD = (
    selectinload(Cart.items).selectinload(CartItem.product),
    selectinload(Cart.items).selectinload(CartItem.variant),
    selectinload(Cart.user),
)


@dataclass(frozen=True)
class Shopper:
    user: User | None = None
    guest_token: str | None = None


def _cap(product: Product, variant: ProductVariant | None, limit: int) -> int:
    return variant_service.stock_cap(product, variant, limit)


def _purchasable(product: Product, variant: ProductVariant | None, limit: int) -> bool:
    if variant is not None and not variant.is_active:
        return False
    if variant is None and product.has_variants:
        return False  # a variant product is only sold through one of its variants
    minimum = variant_service.order_limits(product, limit)[0]
    return bool(
        product.published
        and product.status == StockStatus.AVAILABLE
        and _cap(product, variant, limit) >= max(1, minimum)
    )


def _token(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not _TOKEN.fullmatch(text):
        return None
    return text


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def shopper_actor(shopper: Shopper) -> str:
    """Stable identity for an order idempotency key. Never the raw guest token."""
    if shopper.user is not None:
        return f"user:{shopper.user.id}"
    token = _token(shopper.guest_token)
    if token:
        return f"guest:{_hash(token)}"
    return "anonymous"


async def open_cart(db: AsyncSession, shopper: Shopper) -> Cart | None:
    cart, _token = await _open(db, shopper, create=False)
    return cart


def _empty(anonymous: bool, rates: delivery_service.StoreFees) -> CartRead:
    return CartRead(
        id=None,
        anonymous=anonymous,
        cart_token=None,
        items=[],
        item_count=0,
        subtotal=0,
        shipping=0,
        total=0,
        inside_dhaka=rates.inside,
        dhaka_suburban=rates.suburban,
        outside_dhaka=rates.outside,
        inside_enabled=rates.inside_on,
        suburban_enabled=rates.suburban_on,
        outside_enabled=rates.outside_on,
    )


def _lines(
    cart: Cart, rules: pricing_service.Rules, rates: delivery_service.StoreFees
) -> tuple[list[CartItemRead], int, int, int]:
    items: list[CartItemRead] = []
    subtotal = 0
    count = 0
    items_weight = 0
    for item in cart.items:
        product = item.product
        variant = item.variant
        available = _purchasable(product, variant, rules.max_quantity)
        # The one pricing rule (base % + quantity tiers, capped), worked out on the server.
        line = pricing_service.price_product(product, variant, item.quantity, rules)
        unit_price = line.unit_price
        unit_weight = delivery_service.resolve_item_weight_grams(
            product.weight_grams,
            variant.weight_grams if variant is not None else None,
            rates,
        )
        minimum, maximum = variant_service.order_limits(product, rules.max_quantity)
        if available:
            maximum = _cap(product, variant, rules.max_quantity)
        line_total = line.line_total if available else 0
        if available:
            subtotal += line_total
            count += item.quantity
            items_weight += unit_weight * item.quantity
        items.append(
            CartItemRead(
                id=item.id,
                product_id=product.id,
                variant_id=variant.id if variant is not None else None,
                sku=variant.sku if variant is not None else "",
                min_quantity=minimum,
                max_quantity=maximum,
                title=product.title,
                slug=product.slug,
                image_src=product.image_src,
                unit_price=unit_price,
                quantity=item.quantity,
                line_total=line_total,
                unit_weight_grams=unit_weight,
                available=available,
                regular_price=line.regular_price,
                base_discount_percent=line.base_percent,
                quantity_discount_percent=line.quantity_percent,
                total_discount_percent=line.total_percent,
                pricing=pricing_service.product_pricing(product, rules, variant),
                selection=selection_of(item.selection),
            )
        )
    total_weight = (rates.packaging_weight_grams + items_weight) if count > 0 else 0
    return items, subtotal, count, total_weight


def _preview_breakdown(
    count: int, total_weight_grams: int, rates: delivery_service.StoreFees
) -> tuple[int, int, int, int]:
    if count <= 0:
        return 0, 0, 0, 0
    shipping = delivery_service.preview_shipping(count, rates, total_weight_grams)
    if shipping == 0:
        return 0, 0, 0, 0
    offered_zones = [zone for zone in ("inside", "suburban", "outside") if rates.enabled(zone)]
    if not offered_zones:
        return 0, 0, 0, 0
    bd = delivery_service.calculate_weight_shipping(offered_zones[0], total_weight_grams, rates)
    if bd.total_fee == shipping:
        return shipping, bd.base_fee, bd.extra_weight_fee, bd.extra_steps
    return shipping, shipping, 0, 0


def _read(
    cart: Cart,
    token: str | None,
    rates: delivery_service.StoreFees,
    rules: pricing_service.Rules,
) -> CartRead:
    items, subtotal, count, total_weight = _lines(cart, rules, rates)
    shipping, base_shipping, extra_shipping, extra_steps = _preview_breakdown(
        count, total_weight, rates
    )
    anonymous = cart.user_id is None
    return CartRead(
        id=cart.id,
        anonymous=anonymous,
        cart_token=token if anonymous else None,
        items=items,
        item_count=count,
        subtotal=subtotal,
        shipping=shipping,
        base_shipping=base_shipping,
        extra_weight_shipping=extra_shipping,
        extra_weight_steps=extra_steps,
        total_weight_grams=total_weight,
        total=subtotal + shipping,
        inside_dhaka=rates.inside,
        dhaka_suburban=rates.suburban,
        outside_dhaka=rates.outside,
        inside_enabled=rates.inside_on,
        suburban_enabled=rates.suburban_on,
        outside_enabled=rates.outside_on,
    )


def _owner(cart: Cart) -> CartOwnerRead:
    if cart.user is None:
        return CartOwnerRead(kind="guest")
    return CartOwnerRead(
        kind="user",
        user_id=cart.user.id,
        email=cart.user.email,
        full_name=cart.user.full_name,
        role=str(cart.user.role),
    )


def _admin(
    cart: Cart, rates: delivery_service.StoreFees, rules: pricing_service.Rules
) -> AdminCartRead:
    items, subtotal, count, total_weight = _lines(cart, rules, rates)
    shipping, base_shipping, extra_shipping, extra_steps = _preview_breakdown(
        count, total_weight, rates
    )
    detailed = [
        AdminCartItemRead(
            **item.model_dump(),
            added_at=next(row.created_at for row in cart.items if row.id == item.id),
        )
        for item in items
    ]
    return AdminCartRead(
        id=cart.id,
        owner=_owner(cart),
        items=detailed,
        item_count=count,
        subtotal=subtotal,
        shipping=shipping,
        base_shipping=base_shipping,
        extra_weight_shipping=extra_shipping,
        extra_weight_steps=extra_steps,
        total_weight_grams=total_weight,
        total=subtotal + shipping,
        inside_dhaka=rates.inside,
        dhaka_suburban=rates.suburban,
        outside_dhaka=rates.outside,
        inside_enabled=rates.inside_on,
        suburban_enabled=rates.suburban_on,
        outside_enabled=rates.outside_on,
        created_at=cart.created_at,
        updated_at=cart.updated_at,
    )


def _stmt() -> Select[Cart]:
    return select(Cart).options(*_CART_LOAD)


async def _reload(db: AsyncSession, cart_id: uuid.UUID) -> Cart:
    db.expire_all()
    cart = (await db.execute(_stmt().where(Cart.id == cart_id))).scalar_one()
    return cart


async def _find_user(db: AsyncSession, user: User) -> Cart | None:
    return (await db.execute(_stmt().where(Cart.user_id == user.id))).scalar_one_or_none()


async def _find_guest(db: AsyncSession, token: str | None) -> Cart | None:
    if token is None:
        return None
    found = (
        await db.execute(_stmt().where(Cart.guest_token_hash == _hash(token)))
    ).scalar_one_or_none()
    return found


def _touch(cart: Cart) -> None:
    cart.updated_at = datetime.now(UTC)


async def _merge(db: AsyncSession, user_cart: Cart, guest: Cart) -> None:
    if not guest.items:
        await db.delete(guest)
        await db.commit()
        return
    limit = (await pricing_service.store_rules(db)).max_quantity
    for item in list(guest.items):
        existing = next(
            (
                row
                for row in user_cart.items
                if row.product_id == item.product_id and row.variant_id == item.variant_id
            ),
            None,
        )
        product = item.product
        maximum = variant_service.order_limits(product, limit)[1]
        room = (
            _cap(product, item.variant, limit)
            if _purchasable(product, item.variant, limit)
            else item.quantity
        )
        combined = item.quantity + (existing.quantity if existing else 0)
        quantity = min(room, combined)
        quantity = max(1, min(maximum, quantity))
        if existing is None:
            user_cart.items.append(
                CartItem(
                    product_id=product.id,
                    variant_id=item.variant_id,
                    quantity=quantity,
                    selection=item.selection,
                )
            )
        else:
            existing.quantity = quantity
    _touch(user_cart)
    await db.delete(guest)
    await db.commit()


async def _open(
    db: AsyncSession, shopper: Shopper, *, create: bool
) -> tuple[Cart | None, str | None]:
    token = _token(shopper.guest_token)
    if shopper.user is not None:
        cart = await _find_user(db, shopper.user)
        guest = await _find_guest(db, token)
        if guest is not None and (cart is None or guest.id != cart.id):
            if cart is None:
                if not guest.items and not create:
                    await db.delete(guest)
                    await db.commit()
                    return None, None
                guest.user_id = shopper.user.id
                guest.guest_token_hash = None
                _touch(guest)
                await db.commit()
                return await _reload(db, guest.id), None
            await _merge(db, cart, guest)
            return await _reload(db, cart.id), None
        if cart is None and create:
            cart = Cart(user_id=shopper.user.id)
            db.add(cart)
            await db.commit()
            await db.refresh(cart)
            return await _reload(db, cart.id), None
        return cart, None

    guest = await _find_guest(db, token)
    if guest is not None:
        return guest, token
    if not create:
        return None, None
    raw = secrets.token_urlsafe(32)
    cart = Cart(guest_token_hash=_hash(raw))
    db.add(cart)
    await db.commit()
    await db.refresh(cart)
    return await _reload(db, cart.id), raw


async def _rates(db: AsyncSession) -> delivery_service.StoreFees:
    return await delivery_service.fees(db)


async def get_cart(db: AsyncSession, shopper: Shopper) -> CartRead:
    rates = await _rates(db)
    rules = await pricing_service.store_rules(db)
    cart, token = await _open(db, shopper, create=False)
    if cart is None:
        return _empty(shopper.user is None, rates)
    return _read(cart, token, rates, rules)


async def _product(db: AsyncSession, product_id: uuid.UUID) -> Product:
    product = await db.get(Product, product_id)
    if product is None or not product.published:
        raise NotFoundError("Product not found")
    return product


def _ensure_room(
    product: Product, variant: ProductVariant | None, next_quantity: int, limit: int
) -> None:
    """Refuse a line above min(order limit, stock) or below the product's minimum."""
    if not _purchasable(product, variant, limit):
        raise UnprocessableError("This product cannot be added to the cart")
    minimum, maximum = variant_service.order_limits(product, limit)
    if next_quantity < minimum:
        raise UnprocessableError(f"The minimum order for this product is {minimum}")
    if next_quantity > maximum:
        raise UnprocessableError(variant_service.over_limit_message(maximum))
    if next_quantity > _cap(product, variant, limit):
        raise UnprocessableError(variant_service.NOT_ENOUGH_STOCK)


async def add_item(
    db: AsyncSession,
    shopper: Shopper,
    product_id: uuid.UUID,
    quantity: int,
    choices: list[OptionChoice],
    variant_id: uuid.UUID | None = None,
) -> CartRead:
    cart, token = await _open(db, shopper, create=True)
    if cart is None:
        raise NotFoundError("Cart item not found")
    product = await _product(db, product_id)
    variant = await variant_service.resolve_for_purchase(db, product, variant_id)
    if variant is not None:
        chosen = [
            item.model_dump()
            for item in variant_service.selection_of_variant(content_of(product), variant.options)
        ]
    else:
        chosen = [item.model_dump() for item in resolve_selection(content_of(product), choices)]
    existing = next(
        (
            item
            for item in cart.items
            if item.product_id == product.id
            and item.variant_id == (variant.id if variant is not None else None)
        ),
        None,
    )
    next_quantity = quantity + (existing.quantity if existing else 0)
    limit = (await pricing_service.store_rules(db)).max_quantity
    _ensure_room(product, variant, next_quantity, limit)
    if existing is None:
        cart.items.append(
            CartItem(
                product_id=product.id,
                variant_id=variant.id if variant is not None else None,
                quantity=next_quantity,
                selection=chosen,
            )
        )
    else:
        existing.quantity = next_quantity
        if chosen:
            existing.selection = chosen
    _touch(cart)
    await db.commit()
    rates = await _rates(db)
    rules = await pricing_service.store_rules(db)
    return _read(await _reload(db, cart.id), token, rates, rules)


async def _owned(db: AsyncSession, shopper: Shopper) -> tuple[Cart, str | None]:
    cart, token = await _open(db, shopper, create=False)
    if cart is None:
        raise NotFoundError("Cart item not found")
    return cart, token


async def set_quantity(
    db: AsyncSession, shopper: Shopper, item_id: uuid.UUID, quantity: int
) -> CartRead:
    cart, token = await _owned(db, shopper)
    item = next((row for row in cart.items if row.id == item_id), None)
    if item is None:
        raise NotFoundError("Cart item not found")
    limit = (await pricing_service.store_rules(db)).max_quantity
    _ensure_room(item.product, item.variant, quantity, limit)
    item.quantity = quantity
    _touch(cart)
    await db.commit()
    rates = await _rates(db)
    rules = await pricing_service.store_rules(db)
    return _read(await _reload(db, cart.id), token, rates, rules)


async def remove_item(db: AsyncSession, shopper: Shopper, item_id: uuid.UUID) -> CartRead:
    cart, token = await _owned(db, shopper)
    item = next((row for row in cart.items if row.id == item_id), None)
    if item is None:
        raise NotFoundError("Cart item not found")
    cart.items.remove(item)
    _touch(cart)
    await db.commit()
    rates = await _rates(db)
    rules = await pricing_service.store_rules(db)
    return _read(await _reload(db, cart.id), token, rates, rules)


async def clear_cart(db: AsyncSession, shopper: Shopper) -> CartRead:
    rates = await _rates(db)
    rules = await pricing_service.store_rules(db)
    cart, token = await _open(db, shopper, create=False)
    if cart is None:
        return _empty(shopper.user is None, rates)
    cart.items.clear()
    _touch(cart)
    await db.commit()
    return _read(await _reload(db, cart.id), token, rates, rules)


def _like(term: str) -> str:
    escaped = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _has_items() -> ColumnElement[bool]:
    return select(CartItem.id).where(CartItem.cart_id == Cart.id).exists()


async def list_carts(db: AsyncSession, query: AdminCartQuery) -> AdminCartList:
    conditions = [_has_items()]
    if query.owner == "user":
        conditions.append(Cart.user_id.is_not(None))
    elif query.owner == "guest":
        conditions.append(Cart.guest_token_hash.is_not(None))
    if query.q:
        pattern = _like(query.q)
        user_match = (
            select(User.id)
            .where(User.id == Cart.user_id)
            .where(
                or_(
                    func.lower(User.email).like(pattern, escape="\\"),
                    func.lower(User.full_name).like(pattern, escape="\\"),
                )
            )
            .exists()
        )
        product_match = (
            select(CartItem.id)
            .join(Product, Product.id == CartItem.product_id)
            .where(CartItem.cart_id == Cart.id)
            .where(func.lower(Product.title).like(pattern, escape="\\"))
            .exists()
        )
        conditions.append(or_(user_match, product_match))

    def _apply(stmt: Select[Any]) -> Select[Any]:
        for condition in conditions:
            stmt = stmt.where(condition)
        return stmt

    total = int((await db.execute(_apply(select(func.count()).select_from(Cart)))).scalar_one())
    rows: list[Cart] = list(
        (
            await db.execute(
                _apply(_stmt())
                .order_by(Cart.updated_at.desc(), Cart.id.desc())
                .offset(query.offset)
                .limit(query.page_size)
            )
        )
        .scalars()
        .unique()
        .all()
    )
    metrics = await _metrics(db)
    rates = await _rates(db)
    rules = await pricing_service.store_rules(db)
    return AdminCartList(
        items=[_admin(cart, rates, rules) for cart in rows],
        total=total,
        page=query.page,
        page_size=query.page_size,
        pages=cart_page_count(total, query.page_size),
        metrics=metrics,
    )


async def _metrics(db: AsyncSession) -> AdminCartMetrics:
    populated = _has_items()
    carts, user_carts, guest_carts = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(case((Cart.user_id.is_not(None), 1), else_=0)), 0),
                func.coalesce(func.sum(case((Cart.guest_token_hash.is_not(None), 1), else_=0)), 0),
            )
            .select_from(Cart)
            .where(populated)
        )
    ).one()
    units = (await db.execute(select(func.coalesce(func.sum(CartItem.quantity), 0)))).scalar_one()
    return AdminCartMetrics(
        carts=int(carts or 0),
        user_carts=int(user_carts or 0),
        guest_carts=int(guest_carts or 0),
        units=int(units or 0),
    )


async def get_admin_cart(db: AsyncSession, cart_id: uuid.UUID) -> AdminCartRead:
    cart = (await db.execute(_stmt().where(Cart.id == cart_id))).scalar_one_or_none()
    if cart is None:
        raise NotFoundError("Cart not found")
    rates = await _rates(db)
    rules = await pricing_service.store_rules(db)
    return _admin(cart, rates, rules)
