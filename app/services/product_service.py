import copy
import json
import re
import uuid
from collections.abc import Sequence
from typing import Any

from fastapi import UploadFile
from pydantic import ValidationError
from slugify import slugify
from sqlalchemy import case, delete, func, literal, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.core.logging import get_logger
from app.models.audit_event import AuditAction
from app.models.badge import Badge
from app.models.category import Category
from app.models.inventory import Supplier
from app.models.product import (
    Product,
    ProductBadge,
    ProductSlugRedirect,
    ProductVariant,
    StockStatus,
)
from app.models.user import User
from app.schemas.common import page_count
from app.schemas.product import (
    SLUG_PATTERN,
    AdminProductCard,
    AdminProductList,
    AdminProductMetrics,
    AdminProductQuery,
    AdminProductRead,
    AvailabilityCounts,
    BulkDeleteIssue,
    CatalogQuery,
    CategoryCounts,
    GalleryImage,
    ProductBulkDeleteResult,
    ProductContent,
    ProductCreate,
    ProductUpdate,
    PublicCategoryCounts,
    PublicFaq,
    PublicGalleryImage,
    PublicOptionGroup,
    PublicOptionValue,
    PublicProductCard,
    PublicProductDetail,
    PublicProductList,
    PublicSpec,
    SupplierRef,
    validate_dropship_suggested_bounds,
)
from app.services import (
    audit_service,
    badge_service,
    category_service,
    pricing_service,
    search_text,
    variant_service,
)
from app.services.category_service import CategoryIndex
from app.services.image_storage import (
    copy_owned_media,
    delete_owned_media,
    owned_refs,
    read_image,
    read_video,
    real_uploads,
    store_image,
    store_video,
)
from app.services.pricing_service import CEILING
from app.services.transliteration import bengali_to_latin

_SLUG = re.compile(SLUG_PATTERN)
_logger = get_logger("products")
_CONTENT_LIMIT = 100_000
_RELATED_LIMIT = 8

_Expr = ColumnElement[Any]


def slug_from_title(title: str) -> str:
    # New products only: Bengali is spelled phonetically ("smart-ghori"). Existing
    # slugs are never regenerated, and an explicit slug from the form wins.
    raw = slugify(bengali_to_latin(title), max_length=140, lowercase=True)
    raw = re.sub(r"-{2,}", "-", raw).strip("-")
    if _SLUG.fullmatch(raw):
        return raw
    # Titles with no letters or digits left. Callers append a numeric suffix.
    return "product"


def _prices_ok(price: int, compare_at_price: int | None) -> None:
    if compare_at_price is not None and compare_at_price < price:
        raise UnprocessableError("Compare-at price must be at least the selling price")


# Only the price columns matter: quantity 1, no cap below the 99.99 % ceiling.
_NO_RULES = pricing_service.Rules(tiers=(), max_percent=CEILING)
_PRICING_KEYS = frozenset({"regular_price", "base_discount_percent", "tier_mode", "tiers"})


def _same_prices(fields: dict[str, Any], current: pricing_service.Line | None) -> bool:
    """True when a form re-sends the prices it was shown, so the saved base % is kept."""
    if current is None:
        return False
    price = int(fields.get("price", current.unit_price))
    if "compare_at_price" in fields:
        compare = fields["compare_at_price"]
    else:
        compare = current.regular_price if current.regular_price > current.unit_price else None
    regular = int(compare) if compare is not None and int(compare) > price else price
    return price == current.unit_price and regular == current.regular_price


def _priced(
    fields: dict[str, Any],
    payload: ProductCreate | ProductUpdate,
    current: pricing_service.Line | None,
    rules: pricing_service.Rules,
) -> dict[str, Any]:
    """Turn the admin's regular price + base % into the stored price columns.

    `price` becomes the quantity-1 selling price and `compare_at_price` the regular price
    (None when there is no discount). Sending only price/compare_at_price (the older form)
    clears the saved base %, which is then derived from the two prices.
    """
    out = {key: value for key, value in fields.items() if key not in _PRICING_KEYS}
    regular = fields.get("regular_price")
    sent_base = fields.get("base_discount_percent")
    if regular is None and sent_base is not None and current is not None:
        regular = current.regular_price
    if regular is not None:
        if sent_base is None and current is not None:
            sent_base = current.base_percent
        base = pricing_service.percent(sent_base or 0)
        if base > pricing_service.cap_of(rules):
            raise UnprocessableError("Base discount cannot be more than the maximum discount")
        out["price"] = pricing_service.selling_price(int(regular), base)
        out["compare_at_price"] = int(regular) if out["price"] < int(regular) else None
        out["base_discount"] = pricing_service.to_hundredths(base)
    elif ("price" in fields or "compare_at_price" in fields) and not _same_prices(fields, current):
        out["base_discount"] = None
    if payload.tier_mode is not None and "tier_mode" in payload.model_fields_set:
        out["tier_mode"] = payload.tier_mode
    if payload.tiers is not None and "tiers" in payload.model_fields_set:
        out["tiers"] = pricing_service.tiers_to_json(payload.tiers)
    return out


def _split_content(content: ProductContent, *, title: str) -> tuple[str, str, dict[str, Any]]:
    stored = content.model_dump(mode="json")
    unit_label = str(stored.pop("unit_label"))
    image_alt = str(stored.pop("image_alt")) or title
    encoded = json.dumps(stored, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > _CONTENT_LIMIT:
        raise UnprocessableError("Product details are too large")
    return unit_label, image_alt, stored


def _search(term: str) -> _Expr:
    # Escape LIKE wildcards so a search for "%" cannot scan the whole catalog.
    escaped = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    haystack = func.lower(
        Product.title + literal(" ") + Product.subtitle + literal(" ") + Product.slug
    )
    in_category = Product.category_id.in_(
        select(Category.id).where(func.lower(Category.name).like(f"%{escaped}%", escape="\\"))
    )
    return or_(haystack.like(f"%{escaped}%", escape="\\"), in_category)


def _apply(stmt: Any, conditions: list[_Expr]) -> Any:
    if conditions:
        return stmt.where(*conditions)
    return stmt


async def _count(db: AsyncSession, conditions: list[_Expr]) -> int:
    stmt = _apply(select(func.count()).select_from(Product), conditions)
    return int(await db.scalar(stmt) or 0)


async def allocate_slug(db: AsyncSession, title: str, *, ignore_id: uuid.UUID | None = None) -> str:
    base = slug_from_title(title)[:140].strip("-") or "product"
    candidate = base
    for number in range(2, 100):
        stmt = select(Product.id).where(Product.slug == candidate)
        if ignore_id is not None:
            stmt = stmt.where(Product.id != ignore_id)
        taken = await db.scalar(stmt.limit(1))
        if taken is None:
            return candidate
        suffix = f"-{number}"
        candidate = f"{base[: 160 - len(suffix)]}{suffix}".strip("-")
    return f"product-{uuid.uuid4().hex[:10]}"


async def get_by_id(db: AsyncSession, product_id: uuid.UUID) -> Product:
    product = await db.get(Product, product_id)
    if product is None:
        raise NotFoundError("Product not found")
    return product


async def _saved_images(
    files: list[UploadFile], alts: list[str], fallback_alt: str
) -> list[GalleryImage]:
    uploads = real_uploads(files)
    saved: list[str] = []
    try:
        images: list[GalleryImage] = []
        for index, upload in enumerate(uploads):
            data = await read_image(upload)
            url = store_image(data)
            saved.append(url)
            alt = alts[index] if index < len(alts) and alts[index] else fallback_alt
            images.append(GalleryImage(src=url, alt=alt))
        return images
    except ValidationError as exc:
        delete_owned_media(set(saved))
        raise UnprocessableError("Image text is invalid") from exc
    except Exception:
        delete_owned_media(set(saved))
        raise


async def _saved_videos(
    files: list[UploadFile], alts: list[str], fallback_alt: str
) -> list[GalleryImage]:
    uploads = real_uploads(files)
    saved: list[str] = []
    try:
        videos: list[GalleryImage] = []
        for index, upload in enumerate(uploads):
            url = store_video(await read_video(upload))
            saved.append(url)
            alt = alts[index] if index < len(alts) and alts[index] else fallback_alt
            videos.append(GalleryImage(kind="video", src=url, alt=alt))
        return videos
    except ValidationError as exc:
        delete_owned_media(set(saved))
        raise UnprocessableError("Image text is invalid") from exc
    except Exception:
        delete_owned_media(set(saved))
        raise


# A thumbnail target is a gallery item id, or "video:<n>" for the n-th video uploaded now.
Thumbnail = tuple[str, str]


async def _saved_thumbnails(files: list[UploadFile], targets: list[str]) -> list[Thumbnail]:
    """Store custom video/YouTube thumbnails with the same checks as gallery photos."""
    uploads = real_uploads(files)
    if len(uploads) != len(targets):
        raise UnprocessableError("Thumbnail does not match a video")
    saved: list[Thumbnail] = []
    try:
        for target, upload in zip(targets, uploads, strict=True):
            saved.append((target, store_image(await read_image(upload))))
        return saved
    except Exception:
        delete_owned_media({url for _, url in saved})
        raise


def _with_thumbnails(
    gallery: list[GalleryImage], added: list[GalleryImage], thumbs: list[Thumbnail]
) -> list[GalleryImage]:
    if not thumbs:
        return gallery
    new_videos = [item.id for item in added if item.kind == "video"]
    chosen: dict[str, str] = {}
    for target, url in thumbs:
        if target.startswith("video:") and target[6:].isdigit():
            index = int(target[6:])
            if index >= len(new_videos):
                raise UnprocessableError("Thumbnail does not match a video")
            target = new_videos[index]
        chosen[target] = url
    playable = {item.id for item in gallery if item.kind in ("video", "youtube")}
    if not set(chosen) <= playable:
        raise UnprocessableError("Thumbnail does not match a video")
    return [
        item.model_copy(update={"thumbnail": chosen[item.id]}) if item.id in chosen else item
        for item in gallery
    ]


def _first_photo(gallery: list[GalleryImage]) -> str:
    """The main image falls back to the first gallery photo, never a video."""
    return next((item.src for item in gallery if item.kind == "image" and item.src), "")


def _media_refs(product: Product) -> set[str]:
    content = content_of(product)
    return owned_refs(
        product.image_src,
        content.quality_image_src,
        *(item.src for item in content.gallery),
        *(item.thumbnail for item in content.gallery),
    )


def _merge_gallery(
    base: list[GalleryImage],
    added_images: list[GalleryImage],
    added_videos: list[GalleryImage],
    image_positions: list[int] | None = None,
) -> list[GalleryImage]:
    """Place uploaded gallery images at their original slots when positions are provided."""
    merged = list(base)
    if image_positions and len(image_positions) == len(added_images):
        positioned = sorted(zip(image_positions, added_images, strict=True), key=lambda p: p[0])
        for pos, item in positioned:
            merged.insert(max(0, min(pos, len(merged))), item)
    else:
        merged.extend(added_images)
    merged.extend(added_videos)
    return merged


async def create_product(
    db: AsyncSession,
    payload: ProductCreate,
    images: list[UploadFile] | None = None,
    image_alts: list[str] | None = None,
    quality_image: UploadFile | None = None,
    quality_image_alt: str = "",
    *,
    main_image: UploadFile | None = None,
    image_positions: list[int] | None = None,
    videos: list[UploadFile] | None = None,
    video_alts: list[str] | None = None,
    thumbnails: list[UploadFile] | None = None,
    thumbnail_targets: list[str] | None = None,
) -> Product:
    fallback_alt = payload.content.image_alt or payload.title
    added_images: list[GalleryImage] = []
    added_videos: list[GalleryImage] = []
    thumbs: list[Thumbnail] = []
    main_image_url = ""
    quality_url = ""
    try:
        if main_image is not None and main_image.filename:
            saved_main = await _saved_images([main_image], [fallback_alt], fallback_alt)
            main_image_url = saved_main[0].src
        added_images = await _saved_images(images or [], image_alts or [], fallback_alt)
        added_videos = await _saved_videos(videos or [], video_alts or [], fallback_alt)
        added = [*added_images, *added_videos]
        thumbs = await _saved_thumbnails(thumbnails or [], thumbnail_targets or [])
        if quality_image is not None and quality_image.filename:
            saved = await _saved_images([quality_image], [quality_image_alt], fallback_alt)
            quality_url = saved[0].src
            if not quality_image_alt:
                quality_image_alt = saved[0].alt
        merged = _merge_gallery(
            payload.content.gallery, added_images, added_videos, image_positions
        )
        gallery = _with_thumbnails(merged, added, thumbs)
        if len(gallery) > 12:
            raise UnprocessableError("A product can have at most 12 images")
        image_src = main_image_url or payload.image_src or _first_photo(gallery)
        if not image_src and payload.published:
            raise UnprocessableError("Add a product image")
        payload = payload.model_copy(
            update={
                "image_src": image_src,
                "content": payload.content.model_copy(
                    update={
                        "gallery": gallery,
                        "quality_image_src": quality_url or payload.content.quality_image_src,
                        "quality_image_alt": quality_image_alt or payload.content.quality_image_alt,
                    }
                ),
            }
        )
        return await _insert_product(db, payload)
    except Exception:
        thumb_urls = (url for _, url in thumbs)
        delete_owned_media(
            owned_refs(
                main_image_url,
                *(item.src for item in added_images),
                *(item.src for item in added_videos),
                quality_url,
                *thumb_urls,
            )
        )
        raise


async def _resolve_supplier(db: AsyncSession, supplier_id: uuid.UUID | None) -> Supplier | None:
    if supplier_id is None:
        return None
    supplier = await db.get(Supplier, supplier_id)
    if supplier is None or supplier.is_deleted:
        raise UnprocessableError("Supplier not found")
    return supplier


async def _suppliers_by_id(
    db: AsyncSession, ids: Sequence[uuid.UUID | None]
) -> dict[uuid.UUID, Supplier]:
    unique = list({sid for sid in ids if sid is not None})
    if not unique:
        return {}
    rows = (await db.scalars(select(Supplier).where(Supplier.id.in_(unique)))).all()
    return {row.id: row for row in rows}


async def _insert_product(db: AsyncSession, payload: ProductCreate) -> Product:
    explicit_slug = (payload.slug or "").strip()
    if explicit_slug:
        taken = await db.scalar(select(Product.id).where(Product.slug == explicit_slug).limit(1))
        if taken is not None:
            raise ConflictError("A product with this slug already exists")
        slug = explicit_slug
    else:
        slug = await allocate_slug(db, payload.title)
    # A slug in use now wins over another product's old slug.
    await db.execute(delete(ProductSlugRedirect).where(ProductSlugRedirect.slug == slug))

    category = (
        await category_service.resolve_for_product(
            db, category_id=payload.category_id, legacy_slug=payload.category
        )
        if payload.category_id is not None or payload.category is not None
        else None  # A draft saved before a category was chosen.
    )
    supplier = await _resolve_supplier(db, payload.supplier_id)
    unit_label, image_alt, stored = _split_content(payload.content, title=payload.title)
    badges = await badge_service.resolve(db, payload.badge_ids or [])
    legacy = payload.badge.value if payload.badge else None
    if payload.badge_ids is not None:
        # The chosen badges decide; `badge` follows the built-in ones among them.
        legacy = badge_service.legacy_value(badges)
    sort_order = int(await db.scalar(select(func.max(Product.sort_order))) or 0) + 1
    priced = _priced(
        payload.model_dump(
            include={"price", "compare_at_price", "regular_price", "base_discount_percent"},
            exclude_none=True,
        ),
        payload,
        None,
        await pricing_service.store_rules(db),
    )
    if payload.sku:
        await _ensure_sku_unique(db, payload.sku)
    product = Product(
        slug=slug,
        sku=payload.sku,
        title=payload.title,
        subtitle=payload.subtitle,
        category_id=category.id if category is not None else None,
        supplier_id=supplier.id if supplier is not None else None,
        price=priced.get("price", 0),
        compare_at_price=priced.get("compare_at_price"),
        cost_price=payload.cost_price,
        base_discount=priced.get("base_discount"),
        tier_mode=payload.tier_mode,
        tiers=pricing_service.tiers_to_json(payload.tiers),
        quantity=payload.quantity,
        weight_grams=payload.weight_grams,
        allow_dropshipping=payload.allow_dropshipping,
        dropship_price=payload.dropship_price,
        dropship_suggested_price=payload.dropship_suggested_price,
        dropship_notes=payload.dropship_notes,
        min_sell_price=payload.min_sell_price,
        max_sell_price=payload.max_sell_price,
        status=payload.status.value,
        badge=legacy,
        image_src=payload.image_src,
        image_alt=image_alt,
        unit_label=unit_label,
        featured=payload.featured,
        published=payload.published,
        sort_order=sort_order,
        content=stored,
        min_order_quantity=payload.min_order_quantity,
        max_order_quantity=payload.max_order_quantity,
        seo_title=payload.seo_title,
        seo_description=payload.seo_description,
        seo_keywords=payload.seo_keywords,
    )
    db.add(product)
    try:
        if payload.variants or payload.badge_ids is not None or legacy is not None:
            await db.flush()
        if payload.variants:
            await variant_service.save_variants(
                db, product, payload.content, payload.variants, explicit_status=True
            )
            # Variants carry their own prices; the base % is derived per variant.
            product.base_discount = None
        if payload.badge_ids is not None:
            await badge_service.replace_links(db, product.id, badges)
        elif legacy is not None:
            await badge_service.apply_legacy(db, product.id, legacy)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "sku" in str(exc).lower():
            raise ConflictError("A product with this SKU already exists") from exc
        raise ConflictError("A product with this slug already exists") from exc
    except Exception:
        await db.rollback()
        raise
    await db.refresh(product)
    return product


async def update_product(
    db: AsyncSession,
    product: Product,
    payload: ProductUpdate,
    images: list[UploadFile] | None = None,
    image_alts: list[str] | None = None,
    quality_image: UploadFile | None = None,
    quality_image_alt: str = "",
    *,
    actor: User,
    main_image: UploadFile | None = None,
    image_positions: list[int] | None = None,
    videos: list[UploadFile] | None = None,
    video_alts: list[str] | None = None,
    thumbnails: list[UploadFile] | None = None,
    thumbnail_targets: list[str] | None = None,
) -> Product:
    before = _media_refs(product)
    fallback_alt = (
        payload.content.image_alt
        if payload.content is not None and payload.content.image_alt
        else product.image_alt or product.title
    )
    added_images: list[GalleryImage] = []
    added_videos: list[GalleryImage] = []
    thumbs: list[Thumbnail] = []
    main_image_url = ""
    quality_url = ""
    try:
        if main_image is not None and main_image.filename:
            saved_main = await _saved_images([main_image], [fallback_alt], fallback_alt)
            main_image_url = saved_main[0].src
        added_images = await _saved_images(images or [], image_alts or [], fallback_alt)
        added_videos = await _saved_videos(videos or [], video_alts or [], fallback_alt)
        thumbs = await _saved_thumbnails(thumbnails or [], thumbnail_targets or [])
        if quality_image is not None and quality_image.filename:
            saved = await _saved_images([quality_image], [quality_image_alt], fallback_alt)
            quality_url = saved[0].src
        await _apply_update(
            db,
            product,
            payload,
            added_images,
            added_videos,
            quality_url,
            quality_image_alt,
            actor,
            thumbs,
            main_image_url=main_image_url,
            image_positions=image_positions,
        )
    except Exception:
        thumb_urls = (url for _, url in thumbs)
        delete_owned_media(
            owned_refs(
                main_image_url,
                *(item.src for item in added_images),
                *(item.src for item in added_videos),
                quality_url,
                *thumb_urls,
            )
        )
        raise
    delete_owned_media(before - _media_refs(product))
    return product


async def _apply_update(
    db: AsyncSession,
    product: Product,
    payload: ProductUpdate,
    added_images: list[GalleryImage],
    added_videos: list[GalleryImage],
    quality_url: str,
    quality_image_alt: str,
    actor: User,
    thumbs: list[Thumbnail] | None = None,
    *,
    main_image_url: str = "",
    image_positions: list[int] | None = None,
) -> None:
    before = {
        "price": product.price,
        "compare_at_price": product.compare_at_price,
        "cost_price": product.cost_price,
        "quantity": product.quantity,
        "status": product.status,
    }
    fields = payload.model_dump(
        exclude_unset=True,
        exclude={"content", "category", "category_id", "supplier_id", "variants", "badge_ids"},
    )
    if "supplier_id" in payload.model_fields_set:
        supplier = await _resolve_supplier(db, payload.supplier_id)
        product.supplier_id = supplier.id if supplier is not None else None
    new_badges: list[Badge] | None = None
    if payload.badge_ids is not None:
        new_badges = await badge_service.resolve(db, payload.badge_ids)
        fields["badge"] = badge_service.legacy_value(new_badges)
    if fields.get("min_order_quantity", 0) is None:
        fields.pop("min_order_quantity")
    new_min = int(fields.get("min_order_quantity", product.min_order_quantity))
    new_max = fields.get("max_order_quantity", product.max_order_quantity)
    if new_max is not None and int(new_max) < new_min:
        raise UnprocessableError("Maximum order quantity must be at least the minimum")
    if payload.category_id is not None or payload.category is not None:
        target = await category_service.resolve_for_product(
            db, category_id=payload.category_id, legacy_slug=payload.category
        )
        product.category_id = target.id
    fields = _priced(
        fields,
        payload,
        pricing_service.price_product(product, None, 1, _NO_RULES),
        await pricing_service.store_rules(db),
    )
    price = fields.get("price", product.price)
    if "compare_at_price" in fields:
        compare_at_price = fields["compare_at_price"]
    else:
        compare_at_price = product.compare_at_price
    _prices_ok(int(price), compare_at_price)

    explicit_slug = fields.pop("slug", None)
    new_title_val = fields.get("title")
    if explicit_slug is not None and explicit_slug != product.slug:
        await _change_slug(db, product, str(explicit_slug))
    elif (
        isinstance(new_title_val, str)
        and new_title_val.strip()
        and new_title_val.strip() != product.title.strip()
        and _is_copy_slug(product.slug)
        and not _COPY_TITLE_SUFFIX.search(new_title_val.strip())
    ):
        regenerated_slug = await allocate_slug(db, new_title_val, ignore_id=product.id)
        if regenerated_slug != product.slug:
            await _change_slug(db, product, regenerated_slug)
    for field in ("seo_title", "seo_description", "seo_keywords"):
        if field in fields and fields[field] is None:
            fields.pop(field)

    if "sku" in fields and fields["sku"]:
        await _ensure_sku_unique(db, str(fields["sku"]), ignore_id=product.id)

    eff_dropship = fields.get("dropship_price", product.dropship_price)
    eff_suggested = fields.get("dropship_suggested_price", product.dropship_suggested_price)
    eff_min_sell = fields.get("min_sell_price", product.min_sell_price)
    eff_max_sell = fields.get("max_sell_price", product.max_sell_price)
    try:
        validate_dropship_suggested_bounds(
            dropship_price=eff_dropship,
            dropship_suggested_price=eff_suggested,
            min_sell_price=eff_min_sell,
            max_sell_price=eff_max_sell,
        )
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc

    title = str(fields.get("title", product.title))
    for field, value in fields.items():
        if isinstance(value, StockStatus | ProductBadge):
            value = value.value
        setattr(product, field, value)

    if main_image_url:
        product.image_src = main_image_url

    added = [*added_images, *added_videos]
    has_content = "content" in payload.model_fields_set and payload.content is not None
    if added or quality_url or quality_image_alt or has_content or thumbs:
        content = content_of(product)
        if has_content and payload.content is not None:
            content = payload.content
        merged = _merge_gallery(content.gallery, added_images, added_videos, image_positions)
        gallery = _with_thumbnails(merged, added, thumbs or [])
        if len(gallery) > 12:
            raise UnprocessableError("A product can have at most 12 images")
        updates: dict[str, Any] = {"gallery": gallery}
        if quality_url:
            updates["quality_image_src"] = quality_url
        if quality_image_alt:
            updates["quality_image_alt"] = quality_image_alt
        content = content.model_copy(update=updates)
        unit_label, image_alt, stored = _split_content(content, title=title)
        product.unit_label = unit_label
        product.image_alt = image_alt
        product.content = stored
        if not product.image_src:
            product.image_src = _first_photo(gallery)

    if payload.variants is not None:
        await variant_service.save_variants(
            db,
            product,
            content_of(product),
            payload.variants,
            explicit_status="status" in payload.model_fields_set,
        )
    elif has_content:
        await variant_service.ensure_still_valid(db, product, content_of(product))

    if new_badges is not None:
        await badge_service.replace_links(db, product.id, new_badges)
    elif "badge" in fields:
        await badge_service.apply_legacy(db, product.id, product.badge)

    if product.has_variants:
        # Variants carry their own prices; the base % is derived per variant.
        product.base_discount = None
        # Card price and compare-at always follow the variants, whatever price fields were sent.
        await variant_service.sync_price(db, product)
    _publishable(product)
    await _audit_catalog_changes(db, product, actor, before)
    reval_fields = {
        "title",
        "price",
        "sku",
        "dropship_price",
        "dropship_suggested_price",
        "dropship_notes",
        "image_src",
        "published",
        "allow_dropshipping",
        "slug",
    }
    was_in_stock = bool(
        before.get("status") != "out_of_stock" and int(before.get("quantity") or 0) > 0
    )
    now_in_stock = bool(product.status != "out_of_stock" and int(product.quantity or 0) > 0)
    stock_flipped = was_in_stock != now_in_stock
    if (reval_fields & set(fields)) or has_content or payload.variants is not None or stock_flipped:
        from app.services import storefront_revalidation

        await storefront_revalidation.mark_stores_listing_master_product(
            db, product_id=product.id, product_slug=product.slug
        )
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "sku" in str(exc).lower():
            raise ConflictError("A product with this SKU already exists") from exc
        raise ConflictError("A product with this slug already exists") from exc
    await db.refresh(product)


async def _ensure_sku_unique(
    db: AsyncSession, sku: str, *, ignore_id: uuid.UUID | None = None
) -> None:
    """Reject duplicate product SKU (case-insensitive) when non-empty."""
    stmt = select(Product.id).where(func.lower(Product.sku) == sku.lower())
    if ignore_id is not None:
        stmt = stmt.where(Product.id != ignore_id)
    taken = await db.scalar(stmt.limit(1))
    if taken is not None:
        raise ConflictError("A product with this SKU already exists")


async def _change_slug(db: AsyncSession, product: Product, slug: str) -> None:
    """Give the product a new slug; its old slug keeps resolving to it."""
    taken = await db.scalar(
        select(Product.id).where(Product.slug == slug, Product.id != product.id).limit(1)
    )
    if taken is not None:
        raise ConflictError("A product with this slug already exists")
    await db.execute(delete(ProductSlugRedirect).where(ProductSlugRedirect.slug == slug))
    old = await db.get(ProductSlugRedirect, product.slug)
    if old is None:
        db.add(ProductSlugRedirect(slug=product.slug, product_id=product.id))
    else:
        old.product_id = product.id
    product.slug = slug


def _publishable(product: Product) -> None:
    """A draft may be incomplete. A published product needs a category and a main image."""
    if not product.published:
        return
    if product.category_id is None:
        raise UnprocessableError("Choose a category")
    if not product.image_src:
        raise UnprocessableError("Add a product image")


async def _audit_catalog_changes(
    db: AsyncSession,
    product: Product,
    actor: User,
    before: dict[str, Any],
) -> None:
    price_changes = _field_changes(before, product, ("price", "compare_at_price", "cost_price"))
    if price_changes:
        await audit_service.record(
            db,
            actor_id=actor.id,
            action=AuditAction.PRODUCT_PRICE_UPDATED,
            target_type="product",
            target_id=product.id,
            metadata=price_changes,
        )
    stock_changes = _field_changes(before, product, ("quantity", "status"))
    if stock_changes:
        await audit_service.record(
            db,
            actor_id=actor.id,
            action=AuditAction.PRODUCT_STOCK_UPDATED,
            target_type="product",
            target_id=product.id,
            metadata=stock_changes,
        )


def _field_changes(
    before: dict[str, Any], product: Product, fields: tuple[str, ...]
) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    for field in fields:
        current = getattr(product, field)
        if current == before[field]:
            continue
        changes[field] = {"from": before[field], "to": current}
    return changes


async def delete_product(db: AsyncSession, product: Product) -> None:
    refs = _media_refs(product)
    await badge_service.unlink_product(db, product.id)
    await db.delete(product)
    await db.commit()
    delete_owned_media(refs)


_COPY_TITLE_SUFFIX = re.compile(r"\s+\(Copy(?:\s+(\d+))?\)$")
_COPY_SKU_SUFFIX = re.compile(r"-COPY(?:-(\d+))?$", re.IGNORECASE)
_COPY_SLUG_SUFFIX = re.compile(r"-copy(?:-\d+)?$", re.IGNORECASE)


def _is_copy_slug(slug: str) -> bool:
    return bool(_COPY_SLUG_SUFFIX.search(slug.strip()))


def _duplicate_title(title: str) -> str:
    """Append ` (Copy)` or increment ` (Copy N)` while staying within 200 chars."""
    cleaned = title.strip() or "Product"
    match = _COPY_TITLE_SUFFIX.search(cleaned)
    if match:
        base = cleaned[: match.start()].rstrip()
        next_num = int(match.group(1)) + 1 if match.group(1) else 2
        suffix = f" (Copy {next_num})"
    else:
        base = cleaned
        suffix = " (Copy)"
    return f"{base[: 200 - len(suffix)].rstrip()}{suffix}"


async def _allocate_copy_sku(db: AsyncSession, source_sku: str, taken_lower: set[str]) -> str:
    """Generate a unique variant SKU from `source_sku`, keeping empty SKUs empty."""
    cleaned = source_sku.strip()
    if not cleaned:
        return ""
    base = _COPY_SKU_SUFFIX.sub("", cleaned) or cleaned
    for index in range(1, 100):
        suffix = "-COPY" if index == 1 else f"-COPY-{index}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        folded = candidate.casefold()
        if folded in taken_lower:
            continue
        exists = await db.scalar(
            select(ProductVariant.id).where(func.lower(ProductVariant.sku) == folded).limit(1)
        )
        if exists is None:
            taken_lower.add(folded)
            return candidate
    fallback = f"{base[:50]}-{uuid.uuid4().hex[:8].upper()}"
    taken_lower.add(fallback.casefold())
    return fallback


async def duplicate_product(db: AsyncSession, source: Product, *, actor: User) -> Product:
    """Clone a product as an unpublished Draft with independent media, badges, and variants."""
    new_title = _duplicate_title(source.title)
    new_slug = await allocate_slug(db, new_title)

    # Clone owned media so editing or deleting the duplicate never removes the source's files.
    cloned_media: dict[str, str] = {}

    def _clone_ref(ref: str) -> str:
        if not ref or not ref.startswith("/media/products/"):
            return ref
        if ref in cloned_media:
            return cloned_media[ref]
        copied = copy_owned_media(ref, folder="products")
        if copied is None:
            return ref
        cloned_media[ref] = copied
        return copied

    try:
        new_image_src = _clone_ref(source.image_src)
        new_content: dict[str, Any] = (
            copy.deepcopy(source.content) if isinstance(source.content, dict) else {}
        )
        if isinstance(new_content.get("quality_image_src"), str):
            new_content["quality_image_src"] = _clone_ref(new_content["quality_image_src"])
        raw_gallery = new_content.get("gallery")
        if isinstance(raw_gallery, list):
            for item in raw_gallery:
                if not isinstance(item, dict):
                    continue
                if isinstance(item.get("src"), str):
                    item["src"] = _clone_ref(item["src"])
                if isinstance(item.get("thumbnail"), str):
                    item["thumbnail"] = _clone_ref(item["thumbnail"])

        # Keep active supplier only; silently detach a soft-deleted supplier.
        supplier_id = source.supplier_id
        if supplier_id is not None:
            supplier = await db.get(Supplier, supplier_id)
            if supplier is None or supplier.is_deleted:
                supplier_id = None

        source_variants = await variant_service.list_variants(db, source.id)
        source_badges = (await badge_service.for_products(db, [source.id])).get(source.id, [])

        # Clear any stale redirect claiming the freshly allocated slug.
        await db.execute(delete(ProductSlugRedirect).where(ProductSlugRedirect.slug == new_slug))

        duplicate = Product(
            slug=new_slug,
            title=new_title,
            subtitle=source.subtitle,
            category_id=source.category_id,
            supplier_id=supplier_id,
            price=source.price,
            compare_at_price=source.compare_at_price,
            cost_price=source.cost_price,
            base_discount=source.base_discount,
            tier_mode=source.tier_mode,
            tiers=copy.deepcopy(source.tiers) if isinstance(source.tiers, list) else [],
            quantity=source.quantity,
            status=source.status,
            badge=source.badge,
            image_src=new_image_src,
            image_alt=source.image_alt,
            unit_label=source.unit_label,
            seo_title=source.seo_title,
            seo_description=source.seo_description,
            seo_keywords=source.seo_keywords,
            has_variants=bool(source_variants),
            min_order_quantity=source.min_order_quantity,
            max_order_quantity=source.max_order_quantity,
            featured=False,
            published=False,
            sort_order=source.sort_order,
            content=new_content,
        )
        db.add(duplicate)
        await db.flush()

        taken_skus: set[str] = set()
        for variant in source_variants:
            sku = await _allocate_copy_sku(db, variant.sku, taken_skus)
            db.add(
                ProductVariant(
                    product_id=duplicate.id,
                    options=copy.deepcopy(variant.options),
                    option_key=variant.option_key,
                    sku=sku,
                    price=variant.price,
                    compare_at_price=variant.compare_at_price,
                    cost_price=variant.cost_price,
                    quantity=variant.quantity,
                    is_active=variant.is_active,
                    sort_order=variant.sort_order,
                )
            )

        if source_badges:
            await badge_service.replace_links(db, duplicate.id, source_badges)

        await audit_service.record(
            db,
            actor_id=actor.id,
            action=AuditAction.PRODUCT_DUPLICATED,
            target_type="product",
            target_id=duplicate.id,
            metadata={
                "source_product_id": str(source.id),
                "source_slug": source.slug,
                "new_slug": new_slug,
            },
        )
        await db.commit()
    except Exception:
        await db.rollback()
        delete_owned_media(set(cloned_media.values()))
        raise

    await db.refresh(duplicate)
    return duplicate


async def bulk_delete(db: AsyncSession, ids: list[uuid.UUID]) -> ProductBulkDeleteResult:
    """Delete each product exactly as the single delete does, one at a time.

    Partial success: a missing product is skipped and an unexpected failure is rolled back
    for that product only, so the rest still go. Order lines keep their snapshot (their
    product link becomes empty), the same as a single delete.
    """
    deleted: list[uuid.UUID] = []
    skipped: list[BulkDeleteIssue] = []
    failed: list[BulkDeleteIssue] = []
    for product_id in ids:
        product = await db.get(Product, product_id)
        if product is None:
            skipped.append(
                BulkDeleteIssue(id=product_id, reason="not_found", message="Product not found")
            )
            continue
        try:
            await delete_product(db, product)
        except Exception as exc:
            await db.rollback()
            _logger.error(
                "product_bulk_delete_failed",
                product_id=str(product_id),
                error_type=type(exc).__name__,
            )
            failed.append(
                BulkDeleteIssue(
                    id=product_id, reason="error", message="The product could not be deleted"
                )
            )
            continue
        deleted.append(product_id)
    return ProductBulkDeleteResult(
        requested=len(ids),
        deleted=len(deleted),
        deleted_ids=deleted,
        skipped=skipped,
        failed=failed,
    )


def _admin_order(sort: str) -> tuple[Any, ...]:
    stable = (Product.sort_order.asc(), Product.id.asc())
    if sort == "name-asc":
        return (Product.title.asc(), *stable)
    if sort == "name-desc":
        return (Product.title.desc(), *stable)
    if sort == "price-asc":
        return (Product.price.asc(), *stable)
    if sort == "price-desc":
        return (Product.price.desc(), *stable)
    if sort == "stock-asc":
        rank = case(
            (Product.status == StockStatus.SOLD_OUT.value, 0),
            (Product.quantity.is_(None), 2),
            else_=1,
        )
        return (rank.asc(), Product.quantity.asc().nulls_last(), *stable)
    if sort == "stock-desc":
        rank = case(
            (
                (Product.quantity.is_(None)) & (Product.status != StockStatus.SOLD_OUT.value),
                0,
            ),
            (Product.status == StockStatus.SOLD_OUT.value, 2),
            else_=1,
        )
        return (rank.asc(), Product.quantity.desc().nulls_first(), *stable)
    return (Product.sort_order.asc(), Product.created_at.asc(), Product.id.asc())


def _public_order(sort: str) -> tuple[Any, ...]:
    stable = (Product.sort_order.asc(), Product.id.asc())
    if sort == "price-asc":
        return (Product.price.asc(), *stable)
    if sort == "price-desc":
        return (Product.price.desc(), *stable)
    if sort == "newest":
        return (Product.created_at.desc(), Product.id.desc())
    rank = case(
        (Product.badge == ProductBadge.BEST_SELLER.value, 0),
        (Product.badge == ProductBadge.NEW.value, 1),
        (Product.status == StockStatus.AVAILABLE.value, 2),
        else_=3,
    )
    return (rank.asc(), *stable)


def _admin_scope(index: CategoryIndex, query: AdminProductQuery) -> list[uuid.UUID] | None:
    """Category ids an admin list is limited to. The admin sees hidden categories too."""
    if query.category_id is None and query.category is None:
        return None
    row = (
        index.by_id.get(query.category_id)
        if query.category_id is not None
        else index.by_slug.get(query.category or "")
    )
    if row is None:
        return []
    return index.descendants(row.id) if query.include_descendants else [row.id]


def _admin_filters(
    query: AdminProductQuery, *, scope: list[uuid.UUID] | None, search: bool
) -> list[_Expr]:
    conditions: list[_Expr] = []
    if scope is not None:
        conditions.append(Product.category_id.in_(scope))
    if query.supplier_id is not None:
        conditions.append(Product.supplier_id == query.supplier_id)
    if query.status is not None:
        conditions.append(Product.status == query.status.value)
    if query.visibility == "live":
        conditions.append(Product.published.is_(True))
    elif query.visibility == "hidden":
        conditions.append(Product.published.is_(False))
    if query.min_price is not None:
        conditions.append(Product.price >= query.min_price)
    if query.max_price is not None:
        conditions.append(Product.price <= query.max_price)
    if query.missing_weight is True:
        conditions.append(Product.weight_grams.is_(None))
    elif query.missing_weight is False:
        conditions.append(Product.weight_grams.is_not(None))
    if search and query.q:
        conditions.append(_search(query.q))
    return conditions


def _public_filters(
    query: CatalogQuery,
    *,
    index: CategoryIndex,
    ignore: frozenset[str] = frozenset(),
) -> list[_Expr]:
    conditions: list[_Expr] = [Product.published.is_(True)]
    # Products of a hidden (inactive, or under an inactive ancestor) category are not public.
    hidden = index.hidden_ids()
    if hidden:
        conditions.append(Product.category_id.notin_(hidden))
    if "category" not in ignore:
        scope = category_service.listing_scope(
            index,
            slug=query.category,
            category_id=query.category_id,
            descendants=query.include_descendants,
        )
        if scope is not None:
            conditions.append(Product.category_id.in_(scope))
    if "status" not in ignore and query.statuses:
        conditions.append(Product.status.in_(query.statuses))
    if "price" not in ignore and query.min_price is not None:
        conditions.append(Product.price >= query.min_price)
    if "price" not in ignore and query.max_price is not None:
        conditions.append(Product.price <= query.max_price)
    if "view" not in ignore and query.view == "featured":
        conditions.append(Product.featured.is_(True))
    if "view" not in ignore and query.view == "new":
        conditions.append(Product.badge == ProductBadge.NEW.value)
    if "badge" not in ignore and query.badge is not None:
        conditions.append(Product.badge == query.badge.value)
    if "q" not in ignore:
        tokens = search_text.tokenize(query.q)
        if tokens:
            conditions.append(search_text.product_condition(tokens))
    return conditions


async def _metrics(db: AsyncSession, scope: list[uuid.UUID] | None) -> AdminProductMetrics:
    conditions: list[_Expr] = []
    if scope is not None:
        conditions.append(Product.category_id.in_(scope))
    stmt = _apply(
        select(
            func.count(),
            func.coalesce(func.sum(case((Product.published.is_(True), 1), else_=0)), 0),
            func.coalesce(func.sum(case((Product.published.is_(False), 1), else_=0)), 0),
            func.coalesce(
                func.sum(case((Product.status == StockStatus.SOLD_OUT.value, 1), else_=0)),
                0,
            ),
        ).select_from(Product),
        conditions,
    )
    total, live, hidden, sold_out = (await db.execute(stmt)).one()
    return AdminProductMetrics(
        total=int(total or 0),
        live=int(live or 0),
        hidden=int(hidden or 0),
        sold_out=int(sold_out or 0),
    )


async def _category_counts(
    db: AsyncSession, conditions: list[_Expr], index: CategoryIndex
) -> dict[str, int]:
    """Products per legacy top-level category (`gadgets`, `fashion`) plus `all`.

    A top-level count includes everything below it, so the old two-tab filter keeps its meaning.
    """
    stmt = _apply(
        select(Product.category_id, func.count()).group_by(Product.category_id), conditions
    )
    direct = {cid: int(total) for cid, total in (await db.execute(stmt)).all()}
    rolled = category_service.rollup(index, direct)
    counts = {"all": sum(direct.values()), "gadgets": 0, "fashion": 0}
    for slug in ("gadgets", "fashion"):
        row = index.by_slug.get(slug)
        if row is not None:
            counts[slug] = rolled.get(row.id, 0)
    return counts


def _root_slug(index: CategoryIndex, category_id: uuid.UUID | None) -> str:
    if category_id is None:
        return ""
    root = index.root_of(category_id)
    return root.slug if root is not None else ""


def _category_fields(index: CategoryIndex, product: Product) -> dict[str, Any]:
    row = index.by_id.get(product.category_id) if product.category_id is not None else None
    return {
        "category": _root_slug(index, product.category_id),
        "category_id": product.category_id,
        "category_slug": row.slug if row is not None else "",
        "category_name": row.name if row is not None else "",
    }


def admin_card(
    product: Product,
    index: CategoryIndex,
    badges: Sequence[Badge] = (),
    supplier: Supplier | None = None,
) -> AdminProductCard:
    supplier_ref = SupplierRef(id=supplier.id, name=supplier.name) if supplier is not None else None
    return AdminProductCard(
        id=product.id,
        slug=product.slug,
        sku=product.sku,
        title=product.title,
        subtitle=product.subtitle,
        **_category_fields(index, product),
        category_path=category_service.refs(index, product.category_id),
        supplier_id=product.supplier_id,
        supplier_name=supplier.name if supplier is not None else None,
        supplier=supplier_ref,
        price=product.price,
        compare_at_price=product.compare_at_price,
        cost_price=product.cost_price,
        quantity=product.quantity,
        weight_grams=product.weight_grams,
        allow_dropshipping=product.allow_dropshipping,
        dropship_price=product.dropship_price,
        dropship_suggested_price=product.dropship_suggested_price,
        dropship_notes=product.dropship_notes,
        min_sell_price=product.min_sell_price,
        max_sell_price=product.max_sell_price,
        status=StockStatus(product.status),
        badge=ProductBadge(product.badge) if product.badge else None,
        badges=[badge_service.ref(badge) for badge in badges],
        image_src=product.image_src,
        featured=product.featured,
        published=product.published,
        has_variants=product.has_variants,
        created_at=product.created_at,
    )


def content_of(product: Product) -> ProductContent:
    raw = dict(product.content or {})
    raw["unit_label"] = product.unit_label
    raw["image_alt"] = product.image_alt
    return ProductContent.model_validate(raw)


def admin_read(
    product: Product,
    index: CategoryIndex,
    variants: list[ProductVariant] | None = None,
    badges: Sequence[Badge] = (),
    rules: pricing_service.Rules | None = None,
    supplier: Supplier | None = None,
) -> AdminProductRead:
    content = content_of(product)
    line = pricing_service.price_product(product, None, 1, rules or _NO_RULES)
    return AdminProductRead(
        **admin_card(product, index, badges, supplier).model_dump(),
        content=content,
        regular_price=line.regular_price,
        base_discount_percent=line.base_percent,
        tier_mode="custom" if product.tier_mode == "custom" else "global",
        tiers=list(pricing_service.tiers_from_json(product.tiers)),
        min_order_quantity=product.min_order_quantity,
        max_order_quantity=product.max_order_quantity,
        seo_title=product.seo_title,
        seo_description=product.seo_description,
        seo_keywords=product.seo_keywords,
        variants=variant_service.admin_read(content, variants or []),
        updated_at=product.updated_at,
    )


async def admin_read_full(
    db: AsyncSession, product: Product, index: CategoryIndex
) -> AdminProductRead:
    badges = (await badge_service.for_products(db, [product.id])).get(product.id, [])
    supplier = (
        await db.get(Supplier, product.supplier_id) if product.supplier_id is not None else None
    )
    return admin_read(
        product,
        index,
        await variant_service.list_variants(db, product.id),
        badges,
        await pricing_service.store_rules(db),
        supplier,
    )


def public_card(
    product: Product, index: CategoryIndex, badges: Sequence[Badge] = ()
) -> PublicProductCard:
    return PublicProductCard(
        id=product.id,
        slug=product.slug,
        sku=product.sku,
        title=product.title,
        subtitle=product.subtitle,
        **_category_fields(index, product),
        price=product.price,
        compare_at_price=product.compare_at_price,
        unit_label=product.unit_label,
        image_src=product.image_src,
        image_alt=product.image_alt,
        badge=ProductBadge(product.badge) if product.badge else None,
        badges=badge_service.public(badges),
        status=StockStatus(product.status),
        featured=product.featured,
        has_variants=product.has_variants,
        weight_grams=product.weight_grams,
        updated_at=product.updated_at,
    )


def public_detail(
    product: Product,
    related: list[Product],
    index: CategoryIndex,
    variants: list[ProductVariant] | None = None,
    badges: dict[uuid.UUID, list[Badge]] | None = None,
    rules: pricing_service.Rules | None = None,
) -> PublicProductDetail:
    badges = badges or {}
    limit = (rules or _NO_RULES).max_quantity
    content = content_of(product)
    gallery = [
        PublicGalleryImage(
            kind=item.kind,
            src=item.src,
            youtube_id=item.youtube_id,
            alt=item.alt or product.title,
            thumbnail=item.thumbnail,
        )
        for item in content.gallery
    ]
    if product.image_src and not any(item.kind == "image" for item in gallery):
        # Only videos (or nothing) in the gallery: the main image leads.
        gallery.insert(
            0, PublicGalleryImage(src=product.image_src, alt=product.image_alt or product.title)
        )
    return PublicProductDetail(
        **public_card(product, index, badges.get(product.id, ())).model_dump(),
        category_path=category_service.refs(index, product.category_id),
        seo_title=product.seo_title,
        seo_description=product.seo_description,
        seo_keywords=product.seo_keywords,
        tagline=content.tagline,
        description=content.description,
        stock_label=content.stock_label,
        gallery=gallery,
        highlights=content.highlights,
        suitable_for=content.suitable_for,
        package_items=content.package_items,
        how_to_use=content.how_to_use,
        story_heading=content.story_heading,
        story_body=content.story_body,
        story_bullets=content.story_bullets,
        quality_title=content.quality_title,
        quality_body=content.quality_body,
        quality_image_src=content.quality_image_src,
        quality_image_alt=content.quality_image_alt,
        specs=[
            PublicSpec(label=item.label, value=item.value, group=item.group)
            for item in content.specs
        ],
        faqs=[PublicFaq(question=item.question, answer=item.answer) for item in content.faqs],
        options=[
            PublicOptionGroup(
                id=group.id,
                name=group.name,
                kind=group.kind,
                values=[
                    PublicOptionValue(id=value.id, label=value.label, swatch=value.swatch)
                    for value in group.values
                ],
            )
            for group in content.options
        ],
        variants=variant_service.public_read(product, content, variants or [], limit),
        min_per_order=variant_service.order_limits(product, limit)[0],
        # Plain product: min(order limit, stock). With variants: the order limit (each variant
        # carries its own `max_quantity`).
        max_per_order=(
            variant_service.order_limits(product, limit)[1]
            if product.has_variants
            else variant_service.stock_cap(product, None, limit)
        ),
        pricing=pricing_service.product_pricing(product, rules) if rules is not None else None,
        related=[public_card(item, index, badges.get(item.id, ())) for item in related],
    )


async def list_admin(db: AsyncSession, query: AdminProductQuery) -> AdminProductList:
    index = await category_service.load_index(db)
    scope = _admin_scope(index, query)
    conditions = _admin_filters(query, scope=scope, search=True)
    total = await _count(db, conditions)
    stmt = (
        _apply(select(Product), conditions)
        .options(defer(Product.content))
        .order_by(*_admin_order(query.sort))
        .offset(query.offset)
        .limit(query.page_size)
    )
    rows: list[Product] = list((await db.execute(stmt)).scalars().all())
    badges = await badge_service.for_products(db, [row.id for row in rows])
    suppliers = await _suppliers_by_id(db, [row.supplier_id for row in rows])
    counts = await _category_counts(db, _admin_filters(query, scope=None, search=False), index)
    return AdminProductList(
        items=[
            admin_card(
                product,
                index,
                badges.get(product.id, ()),
                suppliers.get(product.supplier_id) if product.supplier_id is not None else None,
            )
            for product in rows
        ],
        total=total,
        page=query.page,
        page_size=query.page_size,
        pages=page_count(total, query.page_size),
        metrics=await _metrics(db, scope),
        category_counts=CategoryCounts(
            all=counts["all"],
            gadgets=counts["gadgets"],
            fashion=counts["fashion"],
        ),
    )


async def list_public(db: AsyncSession, query: CatalogQuery) -> PublicProductList:
    index = await category_service.load_index(db)
    conditions = _public_filters(query, index=index)
    total = await _count(db, conditions)
    stmt = (
        _apply(select(Product), conditions)
        .options(defer(Product.content))
        .order_by(*_public_order(query.sort))
        .offset(query.offset)
        .limit(query.page_size)
    )
    rows: list[Product] = list((await db.execute(stmt)).scalars().all())
    badges = await badge_service.for_products(db, [row.id for row in rows])
    categories = await _category_counts(
        db, _public_filters(query, index=index, ignore=frozenset({"category"})), index
    )
    availability = {"available": 0, "sold-out": 0, "coming-soon": 0}
    status_stmt = _apply(
        select(Product.status, func.count()).group_by(Product.status),
        _public_filters(query, index=index, ignore=frozenset({"status"})),
    )
    for status, count in (await db.execute(status_stmt)).all():
        if status in availability:
            availability[str(status)] = int(count)
    return PublicProductList(
        items=[public_card(product, index, badges.get(product.id, ())) for product in rows],
        total=total,
        page=query.page,
        page_size=query.page_size,
        pages=page_count(total, query.page_size),
        category_counts=PublicCategoryCounts(
            gadgets=categories["gadgets"],
            fashion=categories["fashion"],
        ),
        availability_counts=AvailabilityCounts(
            available=availability["available"],
            sold_out=availability["sold-out"],
            coming_soon=availability["coming-soon"],
        ),
    )


async def read_public(db: AsyncSession, product_id: uuid.UUID) -> PublicProductDetail:
    return await _public_detail(db, Product.id == product_id)


async def read_public_by_slug(db: AsyncSession, slug: str) -> PublicProductDetail:
    if await db.scalar(select(Product.id).where(Product.slug == slug).limit(1)) is None:
        # A slug the product used before: answer with the product (its current slug).
        moved = await db.scalar(
            select(ProductSlugRedirect.product_id).where(ProductSlugRedirect.slug == slug)
        )
        if moved is not None:
            return await _public_detail(db, Product.id == moved)
    return await _public_detail(db, Product.slug == slug)


async def _public_detail(db: AsyncSession, match: Any) -> PublicProductDetail:
    # Missing and unpublished share one response so a hidden product is not confirmed.
    index = await category_service.load_index(db)
    result = await db.execute(select(Product).where(match, Product.published.is_(True)))
    product = result.scalar_one_or_none()
    if product is None or not index.visible(product.category_id):
        raise NotFoundError("Product not found")
    related = list(
        (
            await db.execute(
                select(Product)
                .where(
                    Product.published.is_(True),
                    Product.category_id == product.category_id,
                    Product.id != product.id,
                )
                .options(defer(Product.content))
                .order_by(Product.featured.desc(), Product.sort_order.asc(), Product.id.asc())
                .limit(_RELATED_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    variants = await variant_service.list_variants(db, product.id) if product.has_variants else []
    badges = await badge_service.for_products(db, [product.id, *(item.id for item in related)])
    rules = await pricing_service.store_rules(db)
    return public_detail(product, related, index, variants, badges, rules)
