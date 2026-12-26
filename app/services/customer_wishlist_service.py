from __future__ import annotations

from uuid import UUID

from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models.customer_wishlist_wallet import CustomerWishlistItem
from app.models.product import Product, ProductVariant, StockStatus
from app.schemas.customer_wishlist_wallet import (
    WishlistCheckResponse,
    WishlistItemInput,
    WishlistItemRead,
    WishlistListResponse,
    WishlistToggleResponse,
)


async def _find_existing(
    db: AsyncSession, user_id: UUID, product_id: UUID, variant_id: UUID | None
) -> CustomerWishlistItem | None:
    stmt = select(CustomerWishlistItem).where(
        CustomerWishlistItem.user_id == user_id,
        CustomerWishlistItem.product_id == product_id,
    )
    if variant_id is None:
        stmt = stmt.where(CustomerWishlistItem.variant_id.is_(None))
    else:
        stmt = stmt.where(CustomerWishlistItem.variant_id == variant_id)
    return await db.scalar(stmt)


async def _count_for_user(db: AsyncSession, user_id: UUID) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(CustomerWishlistItem)
            .where(CustomerWishlistItem.user_id == user_id)
        )
        or 0
    )


async def _validate_target(
    db: AsyncSession, product_id: UUID, variant_id: UUID | None
) -> tuple[Product, ProductVariant | None]:
    product = await db.scalar(select(Product).where(Product.id == product_id))
    if product is None:
        raise NotFoundError("Product not found.")
    variant: ProductVariant | None = None
    if variant_id is not None:
        variant = await db.scalar(
            select(ProductVariant).where(
                ProductVariant.id == variant_id,
                ProductVariant.product_id == product.id,
            )
        )
        if variant is None:
            raise NotFoundError("Product variant not found.")
    return product, variant


def _build_read(
    row: CustomerWishlistItem,
    product: Product,
    variant: ProductVariant | None,
) -> WishlistItemRead:
    price = variant.price if variant is not None else product.price
    compare = variant.compare_at_price if variant is not None else product.compare_at_price
    qty = variant.quantity if variant is not None else product.quantity
    in_stock = (
        product.published
        and product.status == StockStatus.AVAILABLE.value
        and (qty is None or qty > 0)
        and (variant is None or variant.is_active)
    )
    variant_label = ""
    if variant is not None and isinstance(variant.options, dict):
        variant_label = " / ".join(str(v) for v in variant.options.values() if v)
    return WishlistItemRead(
        id=row.id,
        product_id=product.id,
        variant_id=row.variant_id,
        title=product.title,
        slug=product.slug,
        image_src=product.image_src,
        price=int(price),
        compare_at_price=int(compare) if compare is not None else None,
        in_stock=bool(in_stock),
        variant_label=variant_label,
        added_at=row.created_at,
    )


async def list_wishlist(db: AsyncSession, user_id: UUID) -> WishlistListResponse:
    rows = (
        await db.scalars(
            select(CustomerWishlistItem)
            .where(CustomerWishlistItem.user_id == user_id)
            .order_by(desc(CustomerWishlistItem.created_at))
        )
    ).all()
    if not rows:
        return WishlistListResponse(items=[], count=0)

    product_ids = {r.product_id for r in rows}
    variant_ids = {r.variant_id for r in rows if r.variant_id is not None}

    products = {
        p.id: p
        for p in (await db.scalars(select(Product).where(Product.id.in_(product_ids)))).all()
    }
    variants: dict[UUID, ProductVariant] = {}
    if variant_ids:
        variants = {
            v.id: v
            for v in (
                await db.scalars(select(ProductVariant).where(ProductVariant.id.in_(variant_ids)))
            ).all()
        }

    items: list[WishlistItemRead] = []
    for row in rows:
        product = products.get(row.product_id)
        if product is None:
            continue
        variant = variants.get(row.variant_id) if row.variant_id is not None else None
        items.append(_build_read(row, product, variant))

    return WishlistListResponse(items=items, count=len(items))


async def add_wishlist_item(
    db: AsyncSession, user_id: UUID, payload: WishlistItemInput
) -> WishlistItemRead:
    product, variant = await _validate_target(db, payload.product_id, payload.variant_id)
    existing = await _find_existing(db, user_id, payload.product_id, payload.variant_id)
    if existing is not None:
        return _build_read(existing, product, variant)

    row = CustomerWishlistItem(
        user_id=user_id,
        product_id=payload.product_id,
        variant_id=payload.variant_id,
    )
    try:
        db.add(row)
        await db.commit()
        await db.refresh(row)
    except IntegrityError:
        await db.rollback()
        existing = await _find_existing(db, user_id, payload.product_id, payload.variant_id)
        if existing is None:
            raise
        row = existing
    return _build_read(row, product, variant)


async def remove_wishlist_item(db: AsyncSession, user_id: UUID, item_id: UUID) -> None:
    row = await db.scalar(
        select(CustomerWishlistItem).where(
            CustomerWishlistItem.id == item_id,
            CustomerWishlistItem.user_id == user_id,
        )
    )
    if row is None:
        raise NotFoundError("Wishlist item not found.")
    await db.delete(row)
    await db.commit()


async def toggle_wishlist_item(
    db: AsyncSession, user_id: UUID, payload: WishlistItemInput
) -> WishlistToggleResponse:
    existing = await _find_existing(db, user_id, payload.product_id, payload.variant_id)
    if existing is not None:
        await db.delete(existing)
        await db.commit()
        count = await _count_for_user(db, user_id)
        return WishlistToggleResponse(wishlisted=False, item_id=None, count=count)

    await _validate_target(db, payload.product_id, payload.variant_id)
    row = CustomerWishlistItem(
        user_id=user_id,
        product_id=payload.product_id,
        variant_id=payload.variant_id,
    )
    try:
        db.add(row)
        await db.commit()
        await db.refresh(row)
    except IntegrityError:
        await db.rollback()
        existing = await _find_existing(db, user_id, payload.product_id, payload.variant_id)
        row = existing if existing is not None else row
    count = await _count_for_user(db, user_id)
    return WishlistToggleResponse(wishlisted=True, item_id=row.id, count=count)


async def check_wishlist_products(
    db: AsyncSession, user_id: UUID, product_ids: list[UUID]
) -> WishlistCheckResponse:
    count = await _count_for_user(db, user_id)
    if not product_ids:
        return WishlistCheckResponse(wishlisted_product_ids=[], count=count)
    rows = (
        await db.scalars(
            select(CustomerWishlistItem.product_id)
            .where(
                CustomerWishlistItem.user_id == user_id,
                CustomerWishlistItem.product_id.in_(product_ids),
            )
            .distinct()
        )
    ).all()
    return WishlistCheckResponse(wishlisted_product_ids=list(rows), count=count)
