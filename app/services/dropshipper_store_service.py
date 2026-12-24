"""Multi-tenant dropshipper storefront builder & public storefront/checkout service."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import BackgroundTasks
from slugify import slugify
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.models.audit_event import AuditAction
from app.models.category import Category
from app.models.dropshipper_hybrid import DropshipperExternalProduct
from app.models.dropshipper_store import (
    DropshipperStore,
    DropshipperStoreProduct,
    DropshipperStoreSlugRedirect,
    StoreTemplateId,
)
from app.models.dropshipper_subscription import DropshipperSubscription, SubscriptionStatus
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.order import Order
from app.models.product import Product, ProductVariant, StockStatus
from app.models.user import User
from app.schemas.common import page_count
from app.schemas.dropshipper_store import (
    RESERVED_STORE_SLUGS,
    AdminStoreDiagnosticRead,
    DropshipperStoreProductImportRequest,
    DropshipperStoreProductListResponse,
    DropshipperStoreProductRead,
    DropshipperStoreProductUpdate,
    DropshipperStoreRead,
    DropshipperStoreSeoTrackingUpdate,
    DropshipperStoreUpdate,
    PublicStorefrontRead,
    PublicStoreMediaItem,
    PublicStoreOrderCreateRequest,
    PublicStoreOrderCreateResponse,
    PublicStoreOrderQuoteLine,
    PublicStoreOrderQuoteRequest,
    PublicStoreOrderQuoteResponse,
    PublicStoreProductListResponse,
    PublicStoreProductRead,
    PublicStoreReviewListResponse,
    PublicStoreRoutingRead,
    PublicStoreVariantRead,
    StoreBrandConfig,
    StoreHeroConfig,
    StorePublishBlocker,
    StorePublishBlockerCode,
    StorePublishReadiness,
    StoreSectionConfig,
    StoreThemeConfig,
)
from app.schemas.dropshipper_subscription import PublicStorePlanFeatures
from app.schemas.dropshipping import (
    DropshipOrderCreateRequest,
    DropshipOrderItemInput,
    DropshipOrderQuoteRequest,
)
from app.schemas.order import purchase_event_id
from app.services import audit_service, dropship_order_service, meta_capi

_VALID_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,78}[a-z0-9])?$")

_BLOCKER_COPY: dict[StorePublishBlockerCode, tuple[str, str]] = {
    "partner_suspended": (
        "Your partner account is suspended. Contact support before going live.",
        "আপনার পার্টনার অ্যাকাউন্ট সাসপেন্ড আছে। লাইভ করার আগে সাপোর্টে যোগাযোগ করুন।",
    ),
    "partner_not_approved": (
        "Your partner application must be approved before your store can go live.",
        "স্টোর লাইভ করার আগে আপনার পার্টনার আবেদন অনুমোদিত হতে হবে।",
    ),
    "plan_hold": (
        "Your paid subscription has expired and is on hold. Renew your plan to publish.",
        "আপনার পেইড সাবস্ক্রিপশনের মেয়াদ শেষ হয়ে হোল্ডে আছে। পাবলিশ করতে প্ল্যান রিনিউ করুন।",
    ),
    "no_products": (
        "Add at least one active product to your store before going live.",
        "স্টোর লাইভ করার আগে অন্তত একটি সক্রিয় পণ্য যোগ করুন।",
    ),
    "shop_name_missing": (
        "Add your shop name in Brand & Hero before going live.",
        "স্টোর লাইভ করার আগে ব্র্যান্ড সেটিংসে শপের নাম যোগ করুন।",
    ),
    "shop_phone_missing": (
        "Add your contact phone number in Brand & Hero before going live.",
        "স্টোর লাইভ করার আগে ব্র্যান্ড সেটিংসে যোগাযোগের ফোন নম্বর যোগ করুন।",
    ),
}


class StoreSlugRedirectError(Exception):
    """Raised when a requested slug is a historical slug that permanently redirects."""

    def __init__(self, target_slug: str) -> None:
        super().__init__(target_slug)
        self.target_slug = target_slug


def _default_sections() -> list[dict[str, Any]]:
    return [
        {
            "id": "hero",
            "type": "hero",
            "enabled": True,
            "title": "",
            "subtitle": "",
            "order": 0,
        },
        {
            "id": "trust_badges",
            "type": "trust_badges",
            "enabled": True,
            "title": "Why Shop With Us",
            "subtitle": "",
            "order": 1,
        },
        {
            "id": "featured_products",
            "type": "featured_products",
            "enabled": True,
            "title": "Featured Collection",
            "subtitle": "Hand-picked bestsellers",
            "order": 2,
        },
        {
            "id": "categories",
            "type": "categories",
            "enabled": True,
            "title": "Shop by Category",
            "subtitle": "",
            "order": 3,
        },
        {
            "id": "all_products",
            "type": "all_products",
            "enabled": True,
            "title": "All Products",
            "subtitle": "",
            "order": 4,
        },
        {
            "id": "promo_banner",
            "type": "promo_banner",
            "enabled": False,
            "title": "Limited Time Offer",
            "subtitle": "Cash on Delivery across Bangladesh",
            "order": 5,
        },
        {
            "id": "reviews",
            "type": "reviews",
            "enabled": True,
            "title": "Happy Customers",
            "subtitle": "",
            "order": 6,
        },
    ]


def to_ascii_store_slug(raw: str) -> str:
    """Convert any shop name (including Bangla/non-ASCII) to a valid lowercase ASCII slug."""
    cleaned = slugify(
        raw or "",
        max_length=76,
        word_boundary=False,
        regex_pattern=r"[^a-z0-9]+",
    ).strip("-")
    if len(cleaned) < 3 or cleaned in RESERVED_STORE_SLUGS or not _VALID_SLUG_RE.fullmatch(cleaned):
        return f"shop-{uuid.uuid4().hex[:6]}"
    return cleaned[:76]


def _safe_slug(raw: str) -> str:
    return to_ascii_store_slug(raw)


async def _slug_is_taken(
    db: AsyncSession,
    candidate: str,
    *,
    exclude_store_id: uuid.UUID | None = None,
) -> bool:
    if candidate in RESERVED_STORE_SLUGS:
        return True
    store_stmt = select(DropshipperStore.id).where(DropshipperStore.slug == candidate)
    if exclude_store_id is not None:
        store_stmt = store_stmt.where(DropshipperStore.id != exclude_store_id)
    if await db.scalar(store_stmt) is not None:
        return True
    redir_stmt = select(DropshipperStoreSlugRedirect.store_id).where(
        DropshipperStoreSlugRedirect.slug == candidate
    )
    if exclude_store_id is not None:
        redir_stmt = redir_stmt.where(DropshipperStoreSlugRedirect.store_id != exclude_store_id)
    return (await db.scalar(redir_stmt)) is not None


async def _unique_store_slug(
    db: AsyncSession,
    desired: str,
    *,
    exclude_store_id: uuid.UUID | None = None,
) -> str:
    base = to_ascii_store_slug(desired)
    candidate = base
    suffix = 2
    while True:
        if not await _slug_is_taken(db, candidate, exclude_store_id=exclude_store_id):
            return candidate
        candidate = f"{base[:70]}-{suffix}"
        suffix += 1


def _make_blocker(code: StorePublishBlockerCode) -> StorePublishBlocker:
    en_msg, bn_msg = _BLOCKER_COPY[code]
    return StorePublishBlocker(code=code, message=en_msg, message_bn=bn_msg)


async def _count_active_store_products(db: AsyncSession, store_id: uuid.UUID) -> int:
    implesia_count = int(
        await db.scalar(
            select(func.count(DropshipperStoreProduct.id))
            .select_from(DropshipperStoreProduct)
            .join(Product, Product.id == DropshipperStoreProduct.product_id)
            .where(
                DropshipperStoreProduct.store_id == store_id,
                DropshipperStoreProduct.is_active.is_(True),
                Product.published.is_(True),
                Product.allow_dropshipping.is_(True),
                Product.status == StockStatus.AVAILABLE.value,
                Product.dropship_price.is_not(None),
            )
        )
        or 0
    )
    external_count = int(
        await db.scalar(
            select(func.count(DropshipperExternalProduct.id)).where(
                DropshipperExternalProduct.store_id == store_id,
                DropshipperExternalProduct.is_active.is_(True),
            )
        )
        or 0
    )
    return implesia_count + external_count


async def _is_plan_on_hold(db: AsyncSession, dropshipper_id: uuid.UUID) -> bool:
    from app.services import dropship_subscription_service

    # Ensure subscription status reflects current clock before checking hold state.
    await dropship_subscription_service.resolve_effective_plan(db, dropshipper_id)
    sub = (
        await db.execute(
            select(DropshipperSubscription)
            .options(selectinload(DropshipperSubscription.plan))
            .where(DropshipperSubscription.dropshipper_id == dropshipper_id)
        )
    ).scalar_one_or_none()
    if sub is None:
        return False
    price = sub.plan.yearly_price if sub.billing_cycle == "yearly" else sub.plan.monthly_price
    if price <= 0:
        return False
    return sub.status in (SubscriptionStatus.EXPIRED.value, "hold")


async def evaluate_publish_readiness(
    db: AsyncSession,
    store: DropshipperStore | None,
    profile: DropshipperProfile,
) -> StorePublishReadiness:
    blockers: list[StorePublishBlocker] = []

    if profile.status == DropshipperStatus.SUSPENDED.value:
        blockers.append(_make_blocker("partner_suspended"))
    elif profile.status != DropshipperStatus.APPROVED.value:
        blockers.append(_make_blocker("partner_not_approved"))

    if await _is_plan_on_hold(db, profile.user_id):
        blockers.append(_make_blocker("plan_hold"))

    active_products = await _count_active_store_products(db, store.id) if store is not None else 0
    if active_products <= 0:
        blockers.append(_make_blocker("no_products"))

    brand_raw = (store.brand_config if store is not None else None) or {}
    shop_name = str(brand_raw.get("shop_name") or profile.shop_name or "").strip()
    shop_phone = str(brand_raw.get("phone") or profile.shop_phone or "").strip()
    if store is not None:
        # Once the store exists, validate its configured Brand & Hero values directly.
        shop_name = str(brand_raw.get("shop_name") or "").strip()
        shop_phone = str(brand_raw.get("phone") or "").strip()

    if not shop_name:
        blockers.append(_make_blocker("shop_name_missing"))
    if not shop_phone:
        blockers.append(_make_blocker("shop_phone_missing"))

    return StorePublishReadiness(
        can_publish=len(blockers) == 0,
        is_published=bool(store.is_published) if store is not None else False,
        published_at=store.published_at if store is not None else None,
        partner_status=profile.status,
        active_products_count=active_products,
        blockers=blockers,
    )


def _store_to_read(
    store: DropshipperStore,
    *,
    readiness: StorePublishReadiness | None = None,
) -> DropshipperStoreRead:
    from app.schemas.dropshipper_store import (
        sanitize_brand_dict_for_read,
        sanitize_footer_config_for_read,
        sanitize_hero_dict_for_read,
        sanitize_navbar_config_for_read,
        sanitize_pages_config_for_read,
    )

    return DropshipperStoreRead(
        id=store.id,
        dropshipper_id=store.dropshipper_id,
        profile_id=store.profile_id,
        slug=store.slug,
        is_published=store.is_published,
        published_at=store.published_at,
        publish_readiness=readiness,
        template_id=StoreTemplateId(store.template_id),
        default_language="en" if store.default_language == "en" else "bn",
        theme_config=StoreThemeConfig.model_validate(store.theme_config or {}),
        brand_config=StoreBrandConfig.model_validate(
            sanitize_brand_dict_for_read(store.brand_config)
        ),
        hero_config=StoreHeroConfig.model_validate(sanitize_hero_dict_for_read(store.hero_config)),
        sections_config=[
            StoreSectionConfig.model_validate(s) for s in (store.sections_config or [])
        ],
        navbar_config=sanitize_navbar_config_for_read(store.navbar_config),
        footer_config=sanitize_footer_config_for_read(store.footer_config),
        pages_config=sanitize_pages_config_for_read(store.pages_config),
        seo_title=store.seo_title,
        seo_description=store.seo_description,
        seo_og_image_url=store.seo_og_image_url,
        google_site_verification=store.google_site_verification,
        bing_site_verification=store.bing_site_verification,
        meta_pixel_id=store.meta_pixel_id,
        has_meta_capi_token=bool(store.meta_capi_token and store.meta_capi_token.strip()),
        meta_test_event_code=store.meta_test_event_code,
        gtm_id=store.gtm_id,
        ga4_measurement_id=store.ga4_measurement_id,
        tiktok_pixel_id=store.tiktok_pixel_id,
        created_at=store.created_at,
        updated_at=store.updated_at,
    )


def _store_to_public(store: DropshipperStore) -> PublicStorefrontRead:
    """Strictly scrubbed public storefront payload. NEVER includes secrets or wholesale data."""
    from app.schemas.dropshipper_store import (
        sanitize_brand_dict_for_read,
        sanitize_footer_config_for_read,
        sanitize_hero_dict_for_read,
        sanitize_navbar_config_for_read,
        sanitize_pages_config_for_read,
    )

    return PublicStorefrontRead(
        slug=store.slug,
        template_id=StoreTemplateId(store.template_id),
        default_language="en" if store.default_language == "en" else "bn",
        theme_config=StoreThemeConfig.model_validate(store.theme_config or {}),
        brand_config=StoreBrandConfig.model_validate(
            sanitize_brand_dict_for_read(store.brand_config)
        ),
        hero_config=StoreHeroConfig.model_validate(sanitize_hero_dict_for_read(store.hero_config)),
        sections_config=[
            StoreSectionConfig.model_validate(s) for s in (store.sections_config or [])
        ],
        navbar_config=sanitize_navbar_config_for_read(store.navbar_config),
        footer_config=sanitize_footer_config_for_read(store.footer_config),
        pages_config=sanitize_pages_config_for_read(store.pages_config),
        seo_title=store.seo_title,
        seo_description=store.seo_description,
        seo_og_image_url=store.seo_og_image_url,
        google_site_verification=store.google_site_verification,
        bing_site_verification=store.bing_site_verification,
        meta_pixel_id=store.meta_pixel_id,
        gtm_id=store.gtm_id,
        ga4_measurement_id=store.ga4_measurement_id,
        tiktok_pixel_id=store.tiktok_pixel_id,
    )


async def _get_or_provision_store_row(db: AsyncSession, user: User) -> DropshipperStore:
    store = (
        await db.execute(select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id))
    ).scalar_one_or_none()
    if store is not None:
        return store

    profile = (
        await db.execute(select(DropshipperProfile).where(DropshipperProfile.user_id == user.id))
    ).scalar_one_or_none()
    if profile is None or profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError(
            "Only approved dropshippers can manage a storefront",
            code="partner_not_approved",
        )

    slug = await _unique_store_slug(db, profile.shop_slug or profile.shop_name)
    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=slug,
        is_published=False,
        published_at=None,
        template_id=StoreTemplateId.MODERN_TECH.value,
        theme_config=StoreThemeConfig().model_dump(),
        brand_config=StoreBrandConfig(
            shop_name=profile.shop_name,
            tagline=f"Welcome to {profile.shop_name}",
            logo_url=profile.shop_logo_url,
            phone=profile.shop_phone,
            whatsapp=profile.shop_phone,
            address=profile.shop_address,
            facebook_url=profile.business_url,
            announcement_text="Cash on Delivery available nationwide!",
            announcement_enabled=True,
        ).model_dump(),
        hero_config=StoreHeroConfig(
            title=f"Shop Quality Products at {profile.shop_name}",
            subtitle="Fast nationwide delivery with Cash on Delivery.",
            cta_text="Explore Products",
            cta_href="#products",
        ).model_dump(),
        sections_config=_default_sections(),
        seo_title=profile.shop_name[:120],
        seo_description=(
            f"Shop online from {profile.shop_name} with fast delivery across Bangladesh."
        ),
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


async def _load_profile_for_user(db: AsyncSession, user: User) -> DropshipperProfile:
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None:
        raise PermissionDeniedError(
            "Dropshipper partner account is required",
            code="partner_not_approved",
        )
    return profile


async def get_my_store_readiness(db: AsyncSession, user: User) -> StorePublishReadiness:
    profile = await _load_profile_for_user(db, user)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None and profile.status == DropshipperStatus.APPROVED.value:
        store = await _get_or_provision_store_row(db, user)
    return await evaluate_publish_readiness(db, store, profile)


async def get_my_store(db: AsyncSession, user: User) -> DropshipperStoreRead:
    profile = await _load_profile_for_user(db, user)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None:
        if profile.status == DropshipperStatus.SUSPENDED.value:
            raise PermissionDeniedError(
                "Your dropshipper account is suspended",
                code="account_suspended",
            )
        if profile.status != DropshipperStatus.APPROVED.value:
            raise PermissionDeniedError(
                "Only approved dropshippers can manage a storefront",
                code="partner_not_approved",
            )
        store = await _get_or_provision_store_row(db, user)
    readiness = await evaluate_publish_readiness(db, store, profile)
    return _store_to_read(store, readiness=readiness)


def _raise_for_publish_blockers(user: User, readiness: StorePublishReadiness) -> None:
    if readiness.can_publish:
        return
    primary = readiness.blockers[0]
    _ = user
    raise UnprocessableError(
        primary.message,
        details={"blockers": [b.model_dump() for b in readiness.blockers]},
        code=primary.code,
        message_bn=primary.message_bn,
    )


async def publish_my_store(db: AsyncSession, user: User) -> DropshipperStoreRead:
    profile = await _load_profile_for_user(db, user)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None and profile.status == DropshipperStatus.APPROVED.value:
        store = await _get_or_provision_store_row(db, user)

    readiness = await evaluate_publish_readiness(db, store, profile)
    _raise_for_publish_blockers(user, readiness)
    assert store is not None

    now = datetime.now(UTC)
    was_published = bool(store.is_published)
    store.is_published = True
    store.published_at = store.published_at or now if was_published else now
    await audit_service.record(
        db,
        actor_id=user.id,
        action=AuditAction.DROPSHIPPER_STORE_PUBLISHED,
        target_type="dropshipper_store",
        target_id=str(store.id),
        metadata={
            "slug": store.slug,
            "was_published": was_published,
            "published_at": store.published_at.isoformat(),
        },
    )
    if not was_published:
        from app.models.dropshipper_subscription import AccountEventActorType, AccountEventType
        from app.services import dropship_history_service

        await dropship_history_service.record_account_event(
            db,
            dropshipper_id=user.id,
            event_type=AccountEventType.STORE_PUBLISHED,
            actor_type=AccountEventActorType.PARTNER,
            actor_user_id=user.id,
            status="published",
            metadata={"store_id": str(store.id), "slug": store.slug},
        )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(store)
    if not was_published:
        from app.services import dropship_notification_service

        await dropship_notification_service.notify_admin_dropship_event(
            db,
            event_type="store_published",
            title=f"Storefront Published: {profile.shop_name}",
            body=f"{profile.shop_name} published their storefront at /s/{store.slug}.",
            telegram_lines=[
                f"Shop: {profile.shop_name} ({profile.shop_phone})",
                f"Slug: /s/{store.slug}",
            ],
            admin_path=f"/admin/dropshipping/partners/{profile.id}",
            entity_id=str(store.id),
        )
    updated_readiness = await evaluate_publish_readiness(db, store, profile)
    return _store_to_read(store, readiness=updated_readiness)


async def unpublish_my_store(db: AsyncSession, user: User) -> DropshipperStoreRead:
    profile = await _load_profile_for_user(db, user)
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None:
        if profile.status != DropshipperStatus.APPROVED.value:
            raise PermissionDeniedError(
                "Only approved dropshippers can manage a storefront",
                code=(
                    "account_suspended"
                    if profile.status == DropshipperStatus.SUSPENDED.value
                    else "partner_not_approved"
                ),
            )
        store = await _get_or_provision_store_row(db, user)

    was_published = bool(store.is_published)
    previous_published_at = store.published_at.isoformat() if store.published_at else None
    store.is_published = False
    store.published_at = None
    await audit_service.record(
        db,
        actor_id=user.id,
        action=AuditAction.DROPSHIPPER_STORE_UNPUBLISHED,
        target_type="dropshipper_store",
        target_id=str(store.id),
        metadata={
            "slug": store.slug,
            "was_published": was_published,
            "previous_published_at": previous_published_at,
        },
    )
    if was_published:
        from app.models.dropshipper_subscription import AccountEventActorType, AccountEventType
        from app.services import dropship_history_service

        await dropship_history_service.record_account_event(
            db,
            dropshipper_id=user.id,
            event_type=AccountEventType.STORE_UNPUBLISHED,
            actor_type=AccountEventActorType.PARTNER,
            actor_user_id=user.id,
            status="unpublished",
            metadata={"store_id": str(store.id), "slug": store.slug},
        )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(store)
    updated_readiness = await evaluate_publish_readiness(db, store, profile)
    return _store_to_read(store, readiness=updated_readiness)


async def update_my_store(
    db: AsyncSession,
    user: User,
    payload: DropshipperStoreUpdate,
) -> DropshipperStoreRead:
    store = await _get_or_provision_store_row(db, user)
    profile = await _load_profile_for_user(db, user)
    old_slug_for_reval: str | None = None

    if payload.slug is not None and payload.slug != store.slug:
        from datetime import timedelta

        from app.core.config import settings

        cutoff_30d = datetime.now(UTC) - timedelta(days=30)
        recent_changes = int(
            await db.scalar(
                select(func.count(DropshipperStoreSlugRedirect.slug)).where(
                    DropshipperStoreSlugRedirect.store_id == store.id,
                    DropshipperStoreSlugRedirect.created_at >= cutoff_30d,
                )
            )
            or 0
        )
        if recent_changes >= settings.dropship_slug_change_max_per_30d:
            raise ConflictError(
                f"You can change your store slug at most "
                f"{settings.dropship_slug_change_max_per_30d} times every 30 days.",
                code="slug_change_rate_limited",
            )
        if await _slug_is_taken(db, payload.slug, exclude_store_id=store.id):
            raise ConflictError(
                f"Store slug '{payload.slug}' is already taken",
                code="slug_already_taken",
            )
        old_slug = store.slug
        old_slug_for_reval = old_slug
        # Remove any prior redirect for the new slug owned by this store to prevent loops.
        await db.execute(
            delete(DropshipperStoreSlugRedirect).where(
                DropshipperStoreSlugRedirect.slug == payload.slug,
                DropshipperStoreSlugRedirect.store_id == store.id,
            )
        )
        existing_redir = await db.get(DropshipperStoreSlugRedirect, old_slug)
        if existing_redir is None:
            db.add(DropshipperStoreSlugRedirect(slug=old_slug, store_id=store.id))
        else:
            existing_redir.store_id = store.id
        store.slug = payload.slug
        await audit_service.record(
            db,
            actor_id=user.id,
            action=AuditAction.DROPSHIPPER_STORE_SLUG_CHANGED,
            target_type="dropshipper_store",
            target_id=str(store.id),
            metadata={"old_slug": old_slug, "new_slug": payload.slug},
        )

    if payload.template_id is not None and payload.template_id.value != store.template_id:
        if payload.template_id != StoreTemplateId.MODERN_TECH:
            from app.services import dropship_subscription_service

            eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
            if eff.plan.max_templates is not None and eff.plan.max_templates <= 1:
                raise PermissionDeniedError(
                    "Additional storefront templates require a paid plan. "
                    "Upgrade on the Billing page.",
                    code="plan_feature_locked",
                )
        store.template_id = payload.template_id.value
    if payload.default_language is not None:
        store.default_language = payload.default_language
    if payload.theme_config is not None:
        store.theme_config = payload.theme_config.model_dump()
    if payload.brand_config is not None:
        store.brand_config = payload.brand_config.model_dump()
        logo_val = store.brand_config.get("logo_url")
        if logo_val is not None or "logo_url" in payload.brand_config.model_fields_set:
            profile.shop_logo_url = logo_val or None
    if payload.hero_config is not None:
        store.hero_config = payload.hero_config.model_dump()
    if payload.sections_config is not None:
        store.sections_config = [s.model_dump() for s in payload.sections_config]
    if payload.navbar_config is not None:
        store.navbar_config = payload.navbar_config.model_dump()
    if payload.footer_config is not None:
        store.footer_config = payload.footer_config.model_dump()
    if payload.pages_config is not None:
        store.pages_config = payload.pages_config.model_dump()

    if payload.is_published is not None:
        if payload.is_published and not store.is_published:
            readiness = await evaluate_publish_readiness(db, store, profile)
            _raise_for_publish_blockers(user, readiness)
            now = datetime.now(UTC)
            store.is_published = True
            store.published_at = now
            await audit_service.record(
                db,
                actor_id=user.id,
                action=AuditAction.DROPSHIPPER_STORE_PUBLISHED,
                target_type="dropshipper_store",
                target_id=str(store.id),
                metadata={"slug": store.slug, "published_at": now.isoformat()},
            )
            from app.models.dropshipper_subscription import AccountEventActorType, AccountEventType
            from app.services import dropship_history_service

            await dropship_history_service.record_account_event(
                db,
                dropshipper_id=user.id,
                event_type=AccountEventType.STORE_PUBLISHED,
                actor_type=AccountEventActorType.PARTNER,
                actor_user_id=user.id,
                status="published",
                metadata={"store_id": str(store.id), "slug": store.slug},
            )
        elif not payload.is_published and store.is_published:
            previous_published_at = store.published_at.isoformat() if store.published_at else None
            store.is_published = False
            store.published_at = None
            await audit_service.record(
                db,
                actor_id=user.id,
                action=AuditAction.DROPSHIPPER_STORE_UNPUBLISHED,
                target_type="dropshipper_store",
                target_id=str(store.id),
                metadata={
                    "slug": store.slug,
                    "previous_published_at": previous_published_at,
                },
            )
            from app.models.dropshipper_subscription import AccountEventActorType, AccountEventType
            from app.services import dropship_history_service

            await dropship_history_service.record_account_event(
                db,
                dropshipper_id=user.id,
                event_type=AccountEventType.STORE_UNPUBLISHED,
                actor_type=AccountEventActorType.PARTNER,
                actor_user_id=user.id,
                status="unpublished",
                metadata={"store_id": str(store.id), "slug": store.slug},
            )

    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(
        db,
        store_id=store.id,
        slug=store.slug,
        old_slugs=(old_slug_for_reval,) if old_slug_for_reval else (),
    )
    await db.commit()
    await db.refresh(store)
    readiness = await evaluate_publish_readiness(db, store, profile)
    return _store_to_read(store, readiness=readiness)


async def update_my_store_seo_tracking(
    db: AsyncSession,
    user: User,
    payload: DropshipperStoreSeoTrackingUpdate,
) -> DropshipperStoreRead:
    from app.services import dropship_subscription_service

    store = await _get_or_provision_store_row(db, user)
    data = payload.model_dump(exclude_unset=True)

    wants_tracking_pixels = any(
        bool(data.get(field) and str(data[field]).strip())
        for field in (
            "meta_pixel_id",
            "meta_capi_token",
            "meta_test_event_code",
            "gtm_id",
            "ga4_measurement_id",
            "tiktok_pixel_id",
        )
    )
    if wants_tracking_pixels:
        eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
        if not eff.plan.allow_capi_and_gtm:
            from app.core.exceptions import PlanLimitError

            raise PlanLimitError(
                "Meta Pixel, Conversions API (CAPI), Google Tag Manager (GTM), GA4, and "
                "TikTok Pixel require the Growth or Business plan.",
                message_bn=(
                    "Meta Pixel, CAPI, Google Tag Manager (GTM), GA4 এবং TikTok Pixel ব্যবহার করতে "
                    "Growth বা Business প্ল্যানে আপগ্রেড করুন।"
                ),
                required_plan="growth",
                current_plan=eff.plan.slug,
                limit=None,
            )

    for field_name in (
        "seo_title",
        "seo_description",
        "seo_og_image_url",
        "google_site_verification",
        "bing_site_verification",
        "meta_pixel_id",
        "meta_test_event_code",
        "gtm_id",
        "ga4_measurement_id",
        "tiktok_pixel_id",
    ):
        if field_name in data:
            setattr(store, field_name, data[field_name])

    if "meta_capi_token" in data:
        token_val = data["meta_capi_token"]
        store.meta_capi_token = token_val if token_val else None

    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(store)
    return _store_to_read(store)


def _validate_store_product_price(product: Product, selling_price: int) -> int:
    if not product.published or not product.allow_dropshipping or product.dropship_price is None:
        raise UnprocessableError(f"'{product.title}' is not eligible for dropshipping import")
    wholesale = int(product.dropship_price)
    if selling_price < wholesale:
        raise UnprocessableError(
            f"Selling price for '{product.title}' (৳{selling_price}) "
            f"cannot be below wholesale price (৳{wholesale})"
        )
    if product.min_sell_price is not None and selling_price < product.min_sell_price:
        raise UnprocessableError(
            f"Selling price for '{product.title}' must be at least ৳{product.min_sell_price}"
        )
    if product.max_sell_price is not None and selling_price > product.max_sell_price:
        raise UnprocessableError(
            f"Selling price for '{product.title}' cannot exceed ৳{product.max_sell_price}"
        )
    return wholesale


def _store_product_to_read(
    sp: DropshipperStoreProduct, product: Product
) -> DropshipperStoreProductRead:
    wholesale = int(product.dropship_price or 0)
    upstream_ok = bool(
        product.published
        and product.allow_dropshipping
        and product.status == StockStatus.AVAILABLE.value
        and product.dropship_price is not None
    )
    return DropshipperStoreProductRead(
        id=sp.id,
        store_id=sp.store_id,
        product_id=sp.product_id,
        product_slug=product.slug,
        title=sp.custom_title or product.title,
        custom_title=sp.custom_title,
        image_src=product.image_src,
        dropship_price=wholesale,
        min_sell_price=product.min_sell_price,
        max_sell_price=product.max_sell_price,
        selling_price=sp.selling_price,
        compare_at_price=sp.compare_at_price,
        estimated_profit=sp.selling_price - wholesale,
        stock_quantity=product.quantity,
        upstream_available=upstream_ok,
        is_featured=sp.is_featured,
        is_active=sp.is_active,
        sort_order=sp.sort_order,
        created_at=sp.created_at,
        updated_at=sp.updated_at,
    )


async def list_my_store_products(
    db: AsyncSession, user: User
) -> DropshipperStoreProductListResponse:
    store = await _get_or_provision_store_row(db, user)
    rows = (
        await db.execute(
            select(DropshipperStoreProduct, Product)
            .join(Product, Product.id == DropshipperStoreProduct.product_id)
            .where(DropshipperStoreProduct.store_id == store.id)
            .order_by(
                DropshipperStoreProduct.sort_order.asc(),
                DropshipperStoreProduct.created_at.desc(),
            )
        )
    ).all()
    items = [_store_product_to_read(sp, prod) for sp, prod in rows]
    return DropshipperStoreProductListResponse(items=items, total=len(items))


def _validate_compare_at_price(selling_price: int, compare_at_price: int | None) -> None:
    if compare_at_price is not None and compare_at_price < selling_price:
        raise UnprocessableError(
            "Compare-at (MRP) price must be greater than or equal to selling price",
            code="compare_at_below_selling_price",
            message_bn="মূল/MRP মূল্য বিক্রয় মূল্যের সমান বা বেশি হতে হবে।",
        )


async def import_my_store_products(
    db: AsyncSession,
    user: User,
    payload: DropshipperStoreProductImportRequest,
) -> DropshipperStoreProductListResponse:
    store = await _get_or_provision_store_row(db, user)
    product_ids = list({it.product_id for it in payload.items})
    products = (await db.scalars(select(Product).where(Product.id.in_(product_ids)))).all()
    products_by_id = {p.id: p for p in products}

    existing_rows = (
        await db.scalars(
            select(DropshipperStoreProduct).where(
                DropshipperStoreProduct.store_id == store.id,
                DropshipperStoreProduct.product_id.in_(product_ids),
            )
        )
    ).all()
    existing_by_pid = {sp.product_id: sp for sp in existing_rows}

    for item in payload.items:
        product = products_by_id.get(item.product_id)
        if product is None:
            raise NotFoundError("Product not found")
        _validate_store_product_price(product, item.selling_price)
        _validate_compare_at_price(item.selling_price, item.compare_at_price)

        existing = existing_by_pid.get(item.product_id)
        if existing is not None:
            existing.custom_title = item.custom_title
            existing.selling_price = item.selling_price
            existing.compare_at_price = item.compare_at_price
            existing.is_featured = item.is_featured
            existing.is_active = item.is_active
            existing.sort_order = item.sort_order
        else:
            db.add(
                DropshipperStoreProduct(
                    store_id=store.id,
                    product_id=item.product_id,
                    custom_title=item.custom_title,
                    selling_price=item.selling_price,
                    compare_at_price=item.compare_at_price,
                    is_featured=item.is_featured,
                    is_active=item.is_active,
                    sort_order=item.sort_order,
                )
            )

    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    return await list_my_store_products(db, user)


async def update_my_store_product(
    db: AsyncSession,
    user: User,
    store_product_id: uuid.UUID,
    payload: DropshipperStoreProductUpdate,
) -> DropshipperStoreProductRead:
    store = await _get_or_provision_store_row(db, user)
    row = (
        await db.execute(
            select(DropshipperStoreProduct, Product)
            .join(Product, Product.id == DropshipperStoreProduct.product_id)
            .where(
                DropshipperStoreProduct.id == store_product_id,
                DropshipperStoreProduct.store_id == store.id,
            )
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Store product not found")

    sp, product = row
    data = payload.model_dump(exclude_unset=True)
    next_selling = (
        int(data["selling_price"])
        if "selling_price" in data and data["selling_price"] is not None
        else int(sp.selling_price)
    )
    next_compare = data.get("compare_at_price", sp.compare_at_price)
    if "selling_price" in data and data["selling_price"] is not None:
        _validate_store_product_price(product, next_selling)
    if (
        ("selling_price" in data or "compare_at_price" in data)
        and next_compare is not None
        and next_compare < next_selling
    ):
        # If caller raised selling_price without sending compare_at_price, clear stale MRP
        if "compare_at_price" not in data:
            next_compare = None
        else:
            _validate_compare_at_price(next_selling, next_compare)
    sp.selling_price = next_selling
    if "compare_at_price" in data or next_compare is None:
        sp.compare_at_price = next_compare
    if "custom_title" in data:
        sp.custom_title = data["custom_title"]
    if "is_featured" in data and data["is_featured"] is not None:
        sp.is_featured = bool(data["is_featured"])
    if "is_active" in data and data["is_active"] is not None:
        sp.is_active = bool(data["is_active"])
    if "sort_order" in data and data["sort_order"] is not None:
        sp.sort_order = int(data["sort_order"])

    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(
        db, store_id=store.id, slug=store.slug, product_slugs=(product.slug,)
    )
    await db.commit()
    await db.refresh(sp)
    return _store_product_to_read(sp, product)


async def delete_my_store_product(
    db: AsyncSession,
    user: User,
    store_product_id: uuid.UUID,
) -> None:
    store = await _get_or_provision_store_row(db, user)
    sp = (
        await db.execute(
            select(DropshipperStoreProduct).where(
                DropshipperStoreProduct.id == store_product_id,
                DropshipperStoreProduct.store_id == store.id,
            )
        )
    ).scalar_one_or_none()
    if sp is None:
        raise NotFoundError("Store product not found")
    await db.delete(sp)
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()


# ---------------------------------------------------------------------------
# Public Multi-Tenant Storefront & Checkout (ZERO AUTH, ZERO SECRET LEAKAGE)
# ---------------------------------------------------------------------------


async def public_get_store_routing(
    db: AsyncSession,
    slug: str,
) -> PublicStoreRoutingRead:
    """Lightweight read-only routing lookup for proxy.ts (S3/F2).

    Only reveals live stores (store.is_published=True AND partner APPROVED/not suspended).
    Unpublished, suspended, unknown, and old slugs of non-live stores all raise identical 404.
    Zero writes, no commit, no plan/product queries.
    """
    from app.models.storefront_domain import CustomDomainStatus, StorefrontCustomDomain
    from app.schemas.dropshipper_store import PublicStoreRoutingRead

    norm = slug.strip().lower()
    if not norm:
        raise NotFoundError("Store not found")

    row = (
        await db.execute(
            select(DropshipperStore.id, DropshipperStore.slug)
            .join(DropshipperProfile, DropshipperProfile.id == DropshipperStore.profile_id)
            .where(
                DropshipperStore.slug == norm,
                DropshipperStore.is_published.is_(True),
                DropshipperProfile.status == DropshipperStatus.APPROVED.value,
            )
        )
    ).one_or_none()

    if row is not None:
        store_id, canonical_slug = row
        primary_domain = await db.scalar(
            select(StorefrontCustomDomain.hostname)
            .where(
                StorefrontCustomDomain.store_id == store_id,
                StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
                StorefrontCustomDomain.is_primary.is_(True),
            )
            .limit(1)
        )
        return PublicStoreRoutingRead(
            slug=norm,
            canonical_slug=str(canonical_slug),
            redirect_slug=None,
            primary_custom_domain=str(primary_domain) if primary_domain else None,
        )

    redir_row = (
        await db.execute(
            select(DropshipperStore.id, DropshipperStore.slug)
            .select_from(DropshipperStoreSlugRedirect)
            .join(DropshipperStore, DropshipperStore.id == DropshipperStoreSlugRedirect.store_id)
            .join(DropshipperProfile, DropshipperProfile.id == DropshipperStore.profile_id)
            .where(
                DropshipperStoreSlugRedirect.slug == norm,
                DropshipperStore.is_published.is_(True),
                DropshipperProfile.status == DropshipperStatus.APPROVED.value,
            )
        )
    ).one_or_none()
    if redir_row is None:
        raise NotFoundError("Store not found")

    r_store_id, r_slug = redir_row
    r_canonical = str(r_slug)
    r_domain = await db.scalar(
        select(StorefrontCustomDomain.hostname)
        .where(
            StorefrontCustomDomain.store_id == r_store_id,
            StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
            StorefrontCustomDomain.is_primary.is_(True),
        )
        .limit(1)
    )
    return PublicStoreRoutingRead(
        slug=norm,
        canonical_slug=r_canonical,
        redirect_slug=r_canonical if r_canonical != norm else None,
        primary_custom_domain=str(r_domain) if r_domain else None,
    )


async def _get_published_store_by_slug(
    db: AsyncSession,
    slug: str,
    *,
    allow_redirect: bool = True,
) -> tuple[DropshipperStore, DropshipperProfile, User]:
    norm = slug.strip().lower()
    row = (
        await db.execute(
            select(DropshipperStore, DropshipperProfile, User)
            .join(DropshipperProfile, DropshipperProfile.id == DropshipperStore.profile_id)
            .join(User, User.id == DropshipperStore.dropshipper_id)
            .where(
                DropshipperStore.slug == norm,
                DropshipperStore.is_published.is_(True),
                DropshipperProfile.status == DropshipperStatus.APPROVED.value,
            )
        )
    ).one_or_none()
    if row is not None:
        return row[0], row[1], row[2]

    if allow_redirect and norm:
        target_slug = await db.scalar(
            select(DropshipperStore.slug)
            .select_from(DropshipperStoreSlugRedirect)
            .join(DropshipperStore, DropshipperStore.id == DropshipperStoreSlugRedirect.store_id)
            .join(DropshipperProfile, DropshipperProfile.id == DropshipperStore.profile_id)
            .where(
                DropshipperStoreSlugRedirect.slug == norm,
                DropshipperStore.is_published.is_(True),
                DropshipperProfile.status == DropshipperStatus.APPROVED.value,
            )
        )
        if target_slug is not None and target_slug != norm:
            raise StoreSlugRedirectError(target_slug)

    raise NotFoundError("Store not found")


async def _visible_external_product_ids(
    db: AsyncSession,
    store_id: uuid.UUID,
    max_external_products: int | None,
) -> set[uuid.UUID] | None:
    """Return allowed external product IDs (newest N active) or None when unlimited."""
    if max_external_products is None:
        return None
    if max_external_products <= 0:
        return set()
    ids = (
        await db.scalars(
            select(DropshipperExternalProduct.id)
            .where(
                DropshipperExternalProduct.store_id == store_id,
                DropshipperExternalProduct.is_active.is_(True),
            )
            .order_by(
                DropshipperExternalProduct.created_at.desc(),
                DropshipperExternalProduct.id.desc(),
            )
            .limit(max_external_products)
        )
    ).all()
    return set(ids)


async def public_get_store(db: AsyncSession, slug: str) -> PublicStorefrontRead:
    from app.services import (
        dropship_subscription_service,
        storefront_domain_service,
        storefront_engine_service,
    )

    store, _profile, _owner = await _get_published_store_by_slug(db, slug)
    res = _store_to_public(store)
    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    if not plan_feats.allow_capi_and_gtm:
        res.meta_pixel_id = None
        res.gtm_id = None
        res.ga4_measurement_id = None
        res.tiktok_pixel_id = None
    res.plan_features = PublicStorePlanFeatures(
        allow_landing_funnel=plan_feats.allow_landing_funnel,
        hide_powered_by=plan_feats.hide_powered_by,
    )
    res.orders_on_hold = plan_feats.order_hold_active
    pub_ver = await storefront_engine_service.get_public_published_version(db, store)
    res.published_version = pub_ver.model_dump() if pub_ver is not None else None
    res.primary_custom_domain = await storefront_domain_service.get_primary_active_domain_for_store(
        db, store.id
    )
    return res


async def _get_owner_store_for_preview(db: AsyncSession, user: User) -> DropshipperStore:
    return await _get_or_provision_store_row(db, user)


async def preview_my_store(db: AsyncSession, user: User) -> PublicStorefrontRead:
    """Owner-only preview payload (works for draft stores, strictly authenticated)."""
    from app.services import dropship_subscription_service, storefront_engine_service

    store = await _get_owner_store_for_preview(db, user)
    res = _store_to_public(store)
    eff = await dropship_subscription_service.resolve_effective_plan(db, store.dropshipper_id)
    if not eff.plan.allow_capi_and_gtm:
        res.meta_pixel_id = None
        res.gtm_id = None
        res.ga4_measurement_id = None
        res.tiktok_pixel_id = None
    res.plan_features = PublicStorePlanFeatures(
        allow_landing_funnel=eff.plan.allow_landing_funnel,
        hide_powered_by=eff.plan.hide_powered_by,
    )
    draft_ver = await storefront_engine_service.resolve_owner_draft_preview_version(
        db, store, user.id
    )
    res.published_version = draft_ver.model_dump()
    return res


async def public_get_draft_preview(
    db: AsyncSession,
    slug: str,
    token: str,
) -> PublicStorefrontRead:
    """Resolve a signed, expiring draft preview payload (noindex, never cached)."""
    from app.services import dropship_subscription_service, storefront_engine_service

    store, draft_ver = await storefront_engine_service.verify_and_resolve_draft_preview_version(
        db, slug, token
    )
    res = _store_to_public(store)
    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    if not plan_feats.allow_capi_and_gtm:
        res.meta_pixel_id = None
        res.gtm_id = None
        res.ga4_measurement_id = None
        res.tiktok_pixel_id = None
    res.plan_features = PublicStorePlanFeatures(
        allow_landing_funnel=plan_feats.allow_landing_funnel,
        hide_powered_by=plan_feats.hide_powered_by,
    )
    res.published_version = draft_ver.model_dump()
    return res


async def public_list_draft_preview_products(
    db: AsyncSession,
    slug: str,
    token: str,
    *,
    q: str | None = None,
    category: str | None = None,
    featured: bool | None = None,
    page: int = 1,
    page_size: int = 24,
) -> PublicStoreProductListResponse:
    """List active store products for a valid signed draft preview token (works on draft stores)."""
    from app.services import storefront_engine_service

    store, _draft_ver = await storefront_engine_service.verify_and_resolve_draft_preview_version(
        db, slug, token
    )
    return await _list_products_for_store(
        db,
        store,
        q=q,
        category=category,
        featured=featured,
        page=page,
        page_size=page_size,
    )


async def public_get_draft_preview_product(
    db: AsyncSession,
    slug: str,
    product_slug: str,
    token: str,
) -> PublicStoreProductRead:
    """Get one active store product for a signed draft preview token (works on draft stores)."""
    from app.services import storefront_engine_service

    store, _draft_ver = await storefront_engine_service.verify_and_resolve_draft_preview_version(
        db, slug, token
    )
    return await _get_product_for_store(db, store, product_slug)


async def public_list_reviews(
    db: AsyncSession,
    slug: str,
    *,
    product_slug: str | None = None,
    limit: int = 12,
) -> PublicStoreReviewListResponse:
    """Return ONLY real approved/published customer reviews for products listed in this store."""
    from app.models.review import ProductReview
    from app.schemas.dropshipper_store import (
        PublicStoreReviewItem,
        PublicStoreReviewListResponse,
    )

    store, _profile, _owner = await _get_published_store_by_slug(db, slug)
    store_prod_stmt = (
        select(Product.id, Product.slug, Product.title, DropshipperStoreProduct.custom_title)
        .join(DropshipperStoreProduct, DropshipperStoreProduct.product_id == Product.id)
        .where(
            DropshipperStoreProduct.store_id == store.id,
            DropshipperStoreProduct.is_active.is_(True),
            Product.published.is_(True),
        )
    )
    if product_slug and product_slug.strip():
        store_prod_stmt = store_prod_stmt.where(Product.slug == product_slug.strip())
    prod_rows = (await db.execute(store_prod_stmt)).all()
    if not prod_rows:
        return PublicStoreReviewListResponse(items=[], total=0, average_rating=0.0)

    prod_meta = {row[0]: (row[1], row[3] or row[2]) for row in prod_rows}
    product_ids = list(prod_meta.keys())

    reviews = (
        await db.scalars(
            select(ProductReview)
            .where(
                ProductReview.product_id.in_(product_ids),
                ProductReview.is_published.is_(True),
            )
            .order_by(ProductReview.created_at.desc())
            .limit(max(1, min(limit, 50)))
        )
    ).all()

    if not reviews:
        return PublicStoreReviewListResponse(items=[], total=0, average_rating=0.0)

    avg = round(sum(r.rating for r in reviews) / len(reviews), 2)
    items: list[PublicStoreReviewItem] = []
    for r in reviews:
        pslug, ptitle = prod_meta.get(r.product_id, ("", ""))
        reviewer = (r.user.full_name if r.user and r.user.full_name else "Verified Buyer").strip()
        items.append(
            PublicStoreReviewItem(
                id=r.id,
                product_id=r.product_id,
                product_slug=pslug,
                product_title=ptitle,
                reviewer_name=reviewer,
                rating=r.rating,
                headline=r.headline,
                comment=r.comment,
                is_verified_purchase=r.is_verified_purchase,
                created_at=r.created_at,
            )
        )
    return PublicStoreReviewListResponse(items=items, total=len(items), average_rating=avg)


async def admin_store_diagnostic(
    db: AsyncSession,
    *,
    slug: str | None = None,
    profile_id: uuid.UUID | None = None,
) -> AdminStoreDiagnosticRead:
    """Read-only diagnostic showing why a store slug or partner is or is not publicly visible."""
    norm_slug = slug.strip().lower() if slug and slug.strip() else None
    if norm_slug is None and profile_id is None:
        raise UnprocessableError("Provide either slug or profile_id")

    store: DropshipperStore | None = None
    profile: DropshipperProfile | None = None
    redirect_from_slug: str | None = None
    matched_by: Literal[
        "store_slug", "slug_redirect", "profile_shop_slug", "profile_id", "none"
    ] = "none"

    if profile_id is not None:
        profile = await db.get(DropshipperProfile, profile_id)
        if profile is not None:
            matched_by = "profile_id"
            store = await db.scalar(
                select(DropshipperStore).where(DropshipperStore.profile_id == profile.id)
            )
    elif norm_slug is not None:
        store = await db.scalar(select(DropshipperStore).where(DropshipperStore.slug == norm_slug))
        if store is not None:
            matched_by = "store_slug"
            profile = await db.get(DropshipperProfile, store.profile_id)
        else:
            redir = await db.get(DropshipperStoreSlugRedirect, norm_slug)
            if redir is not None:
                store = await db.get(DropshipperStore, redir.store_id)
                if store is not None:
                    matched_by = "slug_redirect"
                    redirect_from_slug = norm_slug
                    profile = await db.get(DropshipperProfile, store.profile_id)
            if store is None:
                profile = await db.scalar(
                    select(DropshipperProfile).where(DropshipperProfile.shop_slug == norm_slug)
                )
                if profile is not None:
                    matched_by = "profile_shop_slug"
                    store = await db.scalar(
                        select(DropshipperStore).where(DropshipperStore.profile_id == profile.id)
                    )

    active_products = await _count_active_store_products(db, store.id) if store is not None else 0
    failing: list[str] = []
    if profile is None:
        failing.append("profile_missing")
    else:
        if profile.status == DropshipperStatus.SUSPENDED.value:
            failing.append("partner_suspended")
        elif profile.status != DropshipperStatus.APPROVED.value:
            failing.append("partner_not_approved")

    if store is None:
        failing.append("store_missing")
    else:
        if not store.is_published:
            failing.append("not_published")
        if norm_slug is not None and matched_by == "profile_shop_slug" and store.slug != norm_slug:
            failing.append("slug_mismatch")

    slug_mismatch = bool(
        store is not None and profile is not None and store.slug != profile.shop_slug
    )
    public_visible = bool(
        store is not None
        and store.is_published
        and profile is not None
        and profile.status == DropshipperStatus.APPROVED.value
        and "slug_mismatch" not in failing
    )

    return AdminStoreDiagnosticRead(
        query_slug=norm_slug,
        matched_by=matched_by,
        store_exists=store is not None,
        store_slug=store.slug if store is not None else None,
        redirect_from_slug=redirect_from_slug,
        is_published=bool(store.is_published) if store is not None else False,
        published_at=store.published_at if store is not None else None,
        profile_exists=profile is not None,
        profile_id=profile.id if profile is not None else None,
        profile_status=profile.status if profile is not None else None,
        profile_shop_name=profile.shop_name if profile is not None else None,
        profile_shop_slug=profile.shop_slug if profile is not None else None,
        slug_mismatch=slug_mismatch,
        active_products_count=active_products,
        public_visible=public_visible,
        failing_conditions=failing,
        public_url=f"/s/{store.slug}" if store is not None else None,
    )


def _extract_media(product: Product) -> list[PublicStoreMediaItem]:
    items: list[PublicStoreMediaItem] = []
    if product.image_src:
        items.append(PublicStoreMediaItem(kind="image", url=product.image_src, alt=product.title))
    content = product.content if isinstance(product.content, dict) else {}
    gallery = content.get("gallery")
    if isinstance(gallery, list):
        for g in gallery:
            if not isinstance(g, dict):
                continue
            kind = g.get("kind")
            if kind == "youtube" and g.get("youtube_id"):
                items.append(
                    PublicStoreMediaItem(
                        kind="youtube",
                        url="",
                        youtube_id=str(g.get("youtube_id") or ""),
                        thumbnail=str(g.get("thumbnail") or ""),
                        alt=str(g.get("alt") or ""),
                    )
                )
            elif g.get("src"):
                items.append(
                    PublicStoreMediaItem(
                        kind="video" if kind == "video" else "image",
                        url=str(g.get("src")),
                        thumbnail=str(g.get("thumbnail") or ""),
                        alt=str(g.get("alt") or ""),
                    )
                )
    return items


def _extract_pdp_blocks(
    content: dict[str, Any],
) -> tuple[list[str], list[dict[str, str]], list[dict[str, str]]]:
    highlights: list[str] = []
    raw_hl = content.get("highlights") or content.get("features") or []
    if isinstance(raw_hl, list):
        for item in raw_hl[:8]:
            text = str(item.get("text") if isinstance(item, dict) else item).strip()
            if text:
                highlights.append(text[:200])

    specs: list[dict[str, str]] = []
    raw_specs = content.get("specifications") or content.get("specs") or []
    if isinstance(raw_specs, list):
        for row in raw_specs[:20]:
            if isinstance(row, dict):
                k = str(row.get("label") or row.get("key") or row.get("name") or "").strip()
                v = str(row.get("value") or "").strip()
                if k and v:
                    specs.append({"label": k[:120], "value": v[:240]})
    elif isinstance(raw_specs, dict):
        for k, v in list(raw_specs.items())[:20]:
            ks = str(k).strip()
            vs = str(v).strip()
            if ks and vs:
                specs.append({"label": ks[:120], "value": vs[:240]})

    faqs: list[dict[str, str]] = []
    raw_faqs = content.get("faqs") or content.get("faq") or []
    if isinstance(raw_faqs, list):
        for row in raw_faqs[:12]:
            if isinstance(row, dict):
                q = str(row.get("question") or row.get("q") or "").strip()
                a = str(row.get("answer") or row.get("a") or "").strip()
                if q and a:
                    faqs.append({"question": q[:200], "answer": a[:1000]})
    return highlights, specs, faqs


def _to_public_product(
    sp: DropshipperStoreProduct,
    product: Product,
    category: Category | None,
    variants: list[ProductVariant],
    *,
    badge_mode: str = "neutral",
) -> PublicStoreProductRead:
    from app.services.warranty_service import build_verified_badge_info, build_warranty_summary

    content = product.content if isinstance(product.content, dict) else {}
    description = str(content.get("description") or "")
    in_stock = product.status == StockStatus.AVAILABLE.value and (
        product.quantity is None or product.quantity > 0
    )
    media = _extract_media(product)
    primary_img = (product.image_src or "").strip()
    if not primary_img:
        for m in media:
            if m.kind == "image" and m.url.strip():
                primary_img = m.url.strip()
                break
    highlights, specs, faqs = _extract_pdp_blocks(content)
    is_verified, verified_label = build_verified_badge_info(product, badge_mode=badge_mode)
    warranty_summary = build_warranty_summary(product)
    return PublicStoreProductRead(
        id=sp.id,
        product_id=product.id,
        slug=product.slug,
        title=sp.custom_title or product.title,
        subtitle=product.subtitle or "",
        description=description,
        category_slug=category.slug if category else "",
        category_name=category.name if category else "",
        selling_price=sp.selling_price,
        compare_at_price=sp.compare_at_price,
        stock_quantity=product.quantity,
        in_stock=in_stock,
        weight_grams=product.weight_grams,
        has_variants=bool(product.has_variants),
        is_featured=sp.is_featured,
        image_src=primary_img,
        media=media,
        highlights=highlights,
        specs=specs,
        faqs=faqs,
        is_verified=is_verified,
        verified_label=verified_label,
        warranty_summary=warranty_summary,
        variants=[
            PublicStoreVariantRead(
                id=v.id,
                options=v.options or {},
                label=" / ".join((v.options or {}).values()),
                sku=v.sku or "",
                selling_price=sp.selling_price,
                stock_quantity=v.quantity,
                weight_grams=v.weight_grams,
                is_active=v.is_active,
            )
            for v in variants
            if v.is_active
        ],
    )


async def _list_products_for_store(
    db: AsyncSession,
    store: DropshipperStore,
    *,
    q: str | None = None,
    category: str | None = None,
    featured: bool | None = None,
    page: int = 1,
    page_size: int = 24,
) -> PublicStoreProductListResponse:
    conds: list[Any] = [
        DropshipperStoreProduct.store_id == store.id,
        DropshipperStoreProduct.is_active.is_(True),
        Product.published.is_(True),
        Product.allow_dropshipping.is_(True),
        Product.status == StockStatus.AVAILABLE.value,
        Product.dropship_price.is_not(None),
    ]
    if featured is True:
        conds.append(DropshipperStoreProduct.is_featured.is_(True))
    if category and category.strip():
        conds.append(Category.slug == category.strip().lower())
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        conds.append(
            func.lower(Product.title).like(term)
            | func.lower(func.coalesce(DropshipperStoreProduct.custom_title, "")).like(term)
        )

    total = int(
        await db.scalar(
            select(func.count(DropshipperStoreProduct.id))
            .select_from(DropshipperStoreProduct)
            .join(Product, Product.id == DropshipperStoreProduct.product_id)
            .outerjoin(Category, Category.id == Product.category_id)
            .where(*conds)
        )
        or 0
    )

    rows = (
        await db.execute(
            select(DropshipperStoreProduct, Product, Category)
            .join(Product, Product.id == DropshipperStoreProduct.product_id)
            .outerjoin(Category, Category.id == Product.category_id)
            .where(*conds)
            .order_by(
                DropshipperStoreProduct.is_featured.desc(),
                DropshipperStoreProduct.sort_order.asc(),
                DropshipperStoreProduct.created_at.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    pids = [prod.id for _sp, prod, _cat in rows]
    variants_by_pid: dict[uuid.UUID, list[ProductVariant]] = {}
    if pids:
        variants = (
            await db.scalars(select(ProductVariant).where(ProductVariant.product_id.in_(pids)))
        ).all()
        for v in variants:
            variants_by_pid.setdefault(v.product_id, []).append(v)

    items = [
        _to_public_product(
            sp,
            prod,
            cat,
            variants_by_pid.get(prod.id, []),
            badge_mode=store.verified_badge_mode,
        )
        for sp, prod, cat in rows
    ]

    # Include active partner external products (`source_type="external"`), capped by plan.
    from app.services import dropship_subscription_service

    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    visible_ext_ids = await _visible_external_product_ids(
        db, store.id, plan_feats.max_external_products
    )
    ext_conds: list[Any] = [
        DropshipperExternalProduct.store_id == store.id,
        DropshipperExternalProduct.is_active.is_(True),
    ]
    if visible_ext_ids is not None:
        if not visible_ext_ids:
            ext_rows: list[DropshipperExternalProduct] = []
        else:
            ext_conds.append(DropshipperExternalProduct.id.in_(visible_ext_ids))
            if featured is not None:
                ext_conds.append(DropshipperExternalProduct.is_featured.is_(featured))
            if q and q.strip():
                ext_conds.append(
                    func.lower(DropshipperExternalProduct.title).like(f"%{q.strip().lower()}%")
                )
            ext_rows = list(
                (
                    await db.scalars(
                        select(DropshipperExternalProduct)
                        .where(*ext_conds)
                        .order_by(
                            DropshipperExternalProduct.is_featured.desc(),
                            DropshipperExternalProduct.created_at.desc(),
                        )
                    )
                ).all()
            )
    else:
        if featured is not None:
            ext_conds.append(DropshipperExternalProduct.is_featured.is_(featured))
        if q and q.strip():
            ext_conds.append(
                func.lower(DropshipperExternalProduct.title).like(f"%{q.strip().lower()}%")
            )
        ext_rows = list(
            (
                await db.scalars(
                    select(DropshipperExternalProduct)
                    .where(*ext_conds)
                    .order_by(
                        DropshipperExternalProduct.is_featured.desc(),
                        DropshipperExternalProduct.created_at.desc(),
                    )
                )
            ).all()
        )
    for ext in ext_rows:
        imgs = list(ext.image_urls or [])
        items.append(
            PublicStoreProductRead(
                id=ext.id,
                product_id=ext.id,
                source_type="external",
                slug=ext.slug,
                title=ext.title,
                subtitle="",
                description=ext.description,
                category_slug="store-exclusive",
                category_name="Store Exclusive",
                selling_price=ext.price,
                compare_at_price=ext.compare_at_price,
                stock_quantity=ext.stock,
                in_stock=ext.stock > 0,
                weight_grams=ext.weight_grams,
                has_variants=False,
                is_featured=ext.is_featured,
                image_src=imgs[0] if imgs else "",
                media=[PublicStoreMediaItem(kind="image", url=u, alt=ext.title) for u in imgs if u],
                variants=[],
            )
        )

    combined_total = total + len(ext_rows)
    return PublicStoreProductListResponse(
        items=items,
        total=combined_total,
        page=page,
        page_size=page_size,
        pages=page_count(combined_total, page_size),
    )


async def public_list_products(
    db: AsyncSession,
    slug: str,
    *,
    q: str | None = None,
    category: str | None = None,
    featured: bool | None = None,
    page: int = 1,
    page_size: int = 24,
) -> PublicStoreProductListResponse:
    store, _profile, _owner = await _get_published_store_by_slug(db, slug)
    return await _list_products_for_store(
        db,
        store,
        q=q,
        category=category,
        featured=featured,
        page=page,
        page_size=page_size,
    )


async def preview_list_products(
    db: AsyncSession,
    user: User,
    *,
    q: str | None = None,
    category: str | None = None,
    featured: bool | None = None,
    page: int = 1,
    page_size: int = 24,
) -> PublicStoreProductListResponse:
    store = await _get_owner_store_for_preview(db, user)
    return await _list_products_for_store(
        db,
        store,
        q=q,
        category=category,
        featured=featured,
        page=page,
        page_size=page_size,
    )


async def _get_product_for_store(
    db: AsyncSession, store: DropshipperStore, product_slug: str
) -> PublicStoreProductRead:
    row = (
        await db.execute(
            select(DropshipperStoreProduct, Product, Category)
            .join(Product, Product.id == DropshipperStoreProduct.product_id)
            .outerjoin(Category, Category.id == Product.category_id)
            .where(
                DropshipperStoreProduct.store_id == store.id,
                DropshipperStoreProduct.is_active.is_(True),
                Product.slug == product_slug,
                Product.published.is_(True),
                Product.allow_dropshipping.is_(True),
                Product.status == StockStatus.AVAILABLE.value,
                Product.dropship_price.is_not(None),
            )
        )
    ).one_or_none()
    if row is not None:
        sp, prod, cat = row
        variants = list(
            (
                await db.scalars(select(ProductVariant).where(ProductVariant.product_id == prod.id))
            ).all()
        )
        return _to_public_product(sp, prod, cat, variants, badge_mode=store.verified_badge_mode)

    ext = await db.scalar(
        select(DropshipperExternalProduct).where(
            DropshipperExternalProduct.store_id == store.id,
            DropshipperExternalProduct.slug == product_slug,
            DropshipperExternalProduct.is_active.is_(True),
        )
    )
    if ext is None:
        raise NotFoundError("Product not found")
    from app.services import dropship_subscription_service

    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    visible_ext_ids = await _visible_external_product_ids(
        db, store.id, plan_feats.max_external_products
    )
    if visible_ext_ids is not None and ext.id not in visible_ext_ids:
        raise NotFoundError("Product not found")
    imgs = list(ext.image_urls or [])
    return PublicStoreProductRead(
        id=ext.id,
        product_id=ext.id,
        source_type="external",
        slug=ext.slug,
        title=ext.title,
        subtitle="",
        description=ext.description,
        category_slug="store-exclusive",
        category_name="Store Exclusive",
        selling_price=ext.price,
        compare_at_price=ext.compare_at_price,
        stock_quantity=ext.stock,
        in_stock=ext.stock > 0,
        weight_grams=ext.weight_grams,
        has_variants=False,
        is_featured=ext.is_featured,
        image_src=imgs[0] if imgs else "",
        media=[PublicStoreMediaItem(kind="image", url=u, alt=ext.title) for u in imgs if u],
        variants=[],
    )


async def public_get_landing_funnel_product(
    db: AsyncSession, slug: str, product_slug: str
) -> PublicStoreProductRead:
    """A-17: Server-side landing funnel gate — 404 when effective plan disallows landing funnels."""
    from app.services import dropship_subscription_service

    store, _profile, _owner = await _get_published_store_by_slug(db, slug)
    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    if not plan_feats.allow_landing_funnel:
        raise NotFoundError("Landing funnel is not available for this store")
    return await public_get_product(db, slug, product_slug)


async def public_get_product(
    db: AsyncSession, slug: str, product_slug: str
) -> PublicStoreProductRead:
    store, _profile, _owner = await _get_published_store_by_slug(db, slug)
    return await _get_product_for_store(db, store, product_slug)


async def preview_get_product(
    db: AsyncSession, user: User, product_slug: str
) -> PublicStoreProductRead:
    store = await _get_owner_store_for_preview(db, user)
    return await _get_product_for_store(db, store, product_slug)


async def _partition_public_items(
    db: AsyncSession,
    store: DropshipperStore,
    req: PublicStoreOrderQuoteRequest,
) -> tuple[list[DropshipOrderItemInput], list[tuple[DropshipperExternalProduct, int]]]:
    pids = list({it.product_id for it in req.items})
    store_products = (
        await db.scalars(
            select(DropshipperStoreProduct).where(
                DropshipperStoreProduct.store_id == store.id,
                DropshipperStoreProduct.product_id.in_(pids),
                DropshipperStoreProduct.is_active.is_(True),
            )
        )
    ).all()
    by_implesia = {sp.product_id: sp for sp in store_products}

    from app.services import dropship_subscription_service

    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    visible_ext_ids = await _visible_external_product_ids(
        db, store.id, plan_feats.max_external_products
    )
    ext_conds = [
        DropshipperExternalProduct.store_id == store.id,
        DropshipperExternalProduct.id.in_(pids),
        DropshipperExternalProduct.is_active.is_(True),
    ]
    if visible_ext_ids is not None:
        if visible_ext_ids:
            ext_conds.append(DropshipperExternalProduct.id.in_(visible_ext_ids))
        else:
            ext_conds.append(DropshipperExternalProduct.id.is_(None))
    ext_products = (await db.scalars(select(DropshipperExternalProduct).where(*ext_conds))).all()
    by_external = {ep.id: ep for ep in ext_products}

    implesia_items: list[DropshipOrderItemInput] = []
    external_items: list[tuple[DropshipperExternalProduct, int]] = []
    for item in req.items:
        if item.source_type == "external" or (
            item.product_id not in by_implesia and item.product_id in by_external
        ):
            ext = by_external.get(item.product_id)
            if ext is None:
                raise UnprocessableError("One or more external items are not available")
            external_items.append((ext, item.quantity))
        else:
            sp = by_implesia.get(item.product_id)
            if sp is None:
                raise UnprocessableError("One or more items are not available in this store")
            implesia_items.append(
                DropshipOrderItemInput(
                    product_id=item.product_id,
                    variant_id=item.variant_id,
                    quantity=item.quantity,
                    selling_price=sp.selling_price,
                )
            )
    return implesia_items, external_items


async def public_quote_order(
    db: AsyncSession,
    slug: str,
    payload: PublicStoreOrderQuoteRequest,
) -> PublicStoreOrderQuoteResponse:
    from app.services import delivery_service

    store, _profile, owner = await _get_published_store_by_slug(db, slug)
    implesia_items, external_items = await _partition_public_items(db, store, payload)

    lines: list[PublicStoreOrderQuoteLine] = []
    subtotal = 0
    shipping = 0
    total_weight = 0
    zone: str = payload.delivery_zone or (
        "inside" if payload.district.strip().lower() == "dhaka" else "outside"
    )

    if implesia_items:
        quote = await dropship_order_service.quote_order(
            db,
            owner,
            DropshipOrderQuoteRequest(
                items=implesia_items,
                district=payload.district,
                area=payload.area,
                delivery_zone=payload.delivery_zone,
            ),
        )
        zone = quote.delivery_zone
        subtotal += quote.customer_subtotal
        shipping += quote.shipping
        total_weight += quote.total_weight_grams
        for line in quote.lines:
            lines.append(
                PublicStoreOrderQuoteLine(
                    product_id=line.product_id,
                    variant_id=line.variant_id,
                    title=line.title,
                    slug=line.slug,
                    image_src=line.image_src,
                    quantity=line.quantity,
                    unit_price=line.selling_price,
                    line_total=line.selling_total,
                )
            )

    if external_items:
        ext_weight = 0
        for ext, qty in external_items:
            line_total = ext.price * qty
            subtotal += line_total
            ext_weight += (ext.weight_grams or 500) * qty
            first_img = (ext.image_urls or [""])[0] if ext.image_urls else ""
            lines.append(
                PublicStoreOrderQuoteLine(
                    product_id=ext.id,
                    variant_id=None,
                    title=ext.title,
                    slug=ext.slug,
                    image_src=first_img,
                    quantity=qty,
                    unit_price=ext.price,
                    line_total=line_total,
                )
            )
        total_weight += ext_weight
        rates = await delivery_service.fees(db)
        breakdown = delivery_service.calculate_weight_shipping(zone, ext_weight, rates)
        shipping += breakdown.total_fee

    return PublicStoreOrderQuoteResponse(
        lines=lines,
        delivery_zone=zone,
        total_weight_grams=total_weight,
        subtotal=subtotal,
        shipping=shipping,
        total=subtotal + shipping,
    )


async def replayed_public_order(
    db: AsyncSession,
    slug: str,
    idempotency_key: str,
) -> PublicStoreOrderCreateResponse | None:
    """Return an already-created storefront order for an idempotency key replay.

    Used before Turnstile verification so a network retry with the same
    ``Idempotency-Key`` does not require a fresh single-use Turnstile token.
    Returns ``None`` when the key is missing, invalid, unknown, or the store
    cannot be resolved.
    """
    cleaned_key = idempotency_key.strip()
    if not cleaned_key or len(cleaned_key) > 128:
        return None
    cleaned_slug = slug.strip().lower()
    if not cleaned_slug:
        return None
    store = await db.scalar(
        select(DropshipperStore).where(
            DropshipperStore.slug == cleaned_slug,
            DropshipperStore.is_published.is_(True),
        )
    )
    if store is None:
        return None
    actor = f"dropshipper:{store.dropshipper_id}"
    existing = await dropship_order_service._replay(db, actor, cleaned_key)
    if existing is None:
        return None
    return PublicStoreOrderCreateResponse(
        order_number=existing.number,
        sub_order_numbers=[existing.number],
        analytics_event_id=purchase_event_id(existing.number),
        status=existing.status,
        subtotal=existing.subtotal,
        shipping=existing.shipping,
        total=existing.total,
        created_at=existing.created_at,
    )


async def public_create_order(
    db: AsyncSession,
    slug: str,
    payload: PublicStoreOrderCreateRequest,
    idempotency_key: str,
    background: BackgroundTasks | None = None,
    *,
    client_ip: str | None = None,
    user_agent: str | None = None,
) -> PublicStoreOrderCreateResponse:
    from app.services import (
        dropship_expiry_service,
        dropship_routing_service,
        dropshipper_hybrid_service,
        order_service,
    )

    store, profile, owner = await _get_published_store_by_slug(db, slug)
    on_hold, _ = await dropship_expiry_service.is_partner_on_order_hold(db, store.dropshipper_id)
    if on_hold:
        contact = profile.shop_phone or store.brand_config.get("phone") or ""
        contact_note = f" Please contact the shop at {contact}." if contact else ""
        raise PermissionDeniedError(
            f"This store is temporarily not taking new orders.{contact_note}",
            code="partner_orders_on_hold",
        )

    # A-14: Per-phone-per-store hourly cap (replaces restrictive 5/hr/IP CGNAT bottleneck).
    from datetime import timedelta

    from app.core.config import settings
    from app.core.exceptions import TooManyRequestsError
    from app.schemas.customer import normalize_bd_phone

    try:
        norm_phone = normalize_bd_phone(payload.phone)
    except ValueError:
        norm_phone = payload.phone.strip()
    phone_cutoff = datetime.now(UTC) - timedelta(hours=1)
    recent_phone_orders = int(
        await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id == store.dropshipper_id,
                Order.phone == norm_phone,
                Order.created_at >= phone_cutoff,
            )
        )
        or 0
    )
    if recent_phone_orders >= settings.rate_limit_store_order_per_phone_hour:
        raise TooManyRequestsError(
            "Too many orders placed with this phone number recently. Please try again later.",
            code="phone_order_rate_limited",
        )
    store_id = store.id
    profile_id = profile.id
    owner_id = owner.id
    auto_forward = bool(profile.auto_forward_orders) and not bool(profile.auto_forward_locked)
    pixel_id = store.meta_pixel_id
    capi_token = store.meta_capi_token
    test_event_code = store.meta_test_event_code
    implesia_items, external_items = await _partition_public_items(db, store, payload)
    ext_specs = [(ext_row.id, qty) for ext_row, qty in external_items]

    sub_numbers: list[str] = []
    primary_order_id: uuid.UUID | None = None
    primary_status = "new"
    primary_created_at = datetime.now(UTC)
    combined_subtotal = 0
    combined_shipping = 0
    combined_total = 0

    if implesia_items:
        # Strict out-of-stock guard: out-of-stock products/variants cannot be ordered on storefronts
        prod_rows_all = (
            await db.scalars(
                select(Product).where(
                    Product.id.in_(list({it.product_id for it in implesia_items}))
                )
            )
        ).all()
        prod_map = {p.id: p for p in prod_rows_all}
        var_ids = [it.variant_id for it in implesia_items if it.variant_id is not None]
        var_map: dict[uuid.UUID, ProductVariant] = {}
        if var_ids:
            for v in (
                await db.scalars(select(ProductVariant).where(ProductVariant.id.in_(var_ids)))
            ).all():
                var_map[v.id] = v
        for it in implesia_items:
            p_row = prod_map.get(it.product_id)
            if (
                p_row is None
                or p_row.status != StockStatus.AVAILABLE.value
                or (p_row.quantity is not None and p_row.quantity <= 0)
            ):
                raise ConflictError(
                    f"'{p_row.title if p_row else 'Item'}' is currently out of stock.",
                    code="out_of_stock",
                )
            if it.variant_id is not None:
                v_row = var_map.get(it.variant_id)
                if v_row is None or (v_row.quantity is not None and v_row.quantity <= 0):
                    raise ConflictError(
                        f"Selected variant for '{p_row.title}' is currently out of stock.",
                        code="out_of_stock",
                    )

        guard_failure: dropship_routing_service.ForwardGuardResult | None = None
        should_forward = False
        if auto_forward:
            stock_checks = [
                dropship_routing_service.StockCheckItem(
                    product_id=it.product_id,
                    variant_id=it.variant_id,
                    quantity=it.quantity,
                    title=str(it.product_id),
                )
                for it in implesia_items
            ]
            # Resolve readable product titles for stock guard messages
            prod_rows = (
                await db.scalars(
                    select(Product).where(
                        Product.id.in_(list({it.product_id for it in implesia_items}))
                    )
                )
            ).all()
            title_by_id = {p.id: p.title for p in prod_rows}
            stock_checks = [
                dropship_routing_service.StockCheckItem(
                    product_id=it.product_id,
                    variant_id=it.variant_id,
                    quantity=it.quantity,
                    title=title_by_id.get(it.product_id, "Product"),
                )
                for it in implesia_items
            ]
            guard_result = await dropship_routing_service.evaluate_forward_guards(
                db,
                profile=profile,
                items=stock_checks,
            )
            if guard_result.ok:
                should_forward = True
            else:
                guard_failure = guard_result

        (
            created,
            was_replayed,
            held_for_admin_review,
        ) = await dropship_order_service.create_order_with_meta(
            db,
            owner,
            DropshipOrderCreateRequest(
                items=implesia_items,
                district=payload.district,
                area=payload.area,
                delivery_zone=payload.delivery_zone,
                customer_name=payload.customer_name,
                phone=payload.phone,
                address=payload.address,
                note=payload.note,
            ),
            idempotency_key=idempotency_key,
            background=background,
            notify_implesia=should_forward,
            skip_forward_guards=True,
            allow_unheld_on_stock_shortage=not should_forward,
            initial_partner_fulfillment_status=(
                "sent_to_implesia" if should_forward else "pending_partner"
            ),
            initial_forwarded_source="auto" if should_forward else None,
            routing_source="auto",
        )

        if not was_replayed:
            imp_order = (
                await db.execute(
                    select(Order).options(selectinload(Order.items)).where(Order.id == created.id)
                )
            ).scalar_one_or_none()
            if imp_order is not None:
                utm_changed = False
                if payload.utm_source:
                    imp_order.utm_source = payload.utm_source
                    utm_changed = True
                if payload.utm_medium:
                    imp_order.utm_medium = payload.utm_medium
                    utm_changed = True
                if payload.utm_campaign:
                    imp_order.utm_campaign = payload.utm_campaign
                    utm_changed = True
                if payload.utm_content:
                    imp_order.utm_content = payload.utm_content
                    utm_changed = True
                if guard_failure is not None:
                    order_service.log_activity(
                        db,
                        imp_order.id,
                        None,
                        "status_changed",
                        "Auto-forward held by guard; awaiting partner action",
                        {
                            "partner_fulfillment_status": "pending_partner",
                            "auto_forward_blocked": True,
                            "guard_code": guard_failure.code,
                            "reason": guard_failure.reason_en,
                        },
                    )
                    await db.commit()
                elif utm_changed:
                    await db.commit()

                from app.services import dropship_notification_service

                effective_guard_failure = guard_failure
                if held_for_admin_review:
                    effective_guard_failure = dropship_routing_service.ForwardGuardResult(
                        ok=False,
                        code="pricing_review_required",
                        reason_en=(
                            "Order price is below the wholesale, minimum selling price, or fee "
                            "floor and requires review before forwarding."
                        ),
                        reason_bn=(
                            "অর্ডারের বিক্রয় মূল্য হোলসেল, ন্যূনতম বিক্রয় মূল্য বা ফি-এর নিচে "
                            "থাকায় অর্ডারটি রিভিউ-এর জন্য আটকে রাখা হয়েছে।"
                        ),
                    )
                    shop_label = imp_order.white_label_shop_name or "Partner Store"
                    shop_phone_label = imp_order.white_label_shop_phone or ""
                    await dropship_notification_service.notify_admin_dropship_event(
                        db,
                        event_type="storefront_pricing_review",
                        title=f"Storefront Order #{imp_order.number} needs review ({shop_label})",
                        body=(
                            f"Storefront order #{imp_order.number} from {shop_label} "
                            f"was held as pending_partner because the selling price is below the "
                            f"wholesale/minimum price or fee floor and needs review."
                        ),
                        telegram_lines=[
                            f"Order: #{imp_order.number}",
                            f"Shop: {shop_label} ({shop_phone_label})",
                            "Status: pending_partner (needs review — pricing floor breached)",
                        ],
                        admin_path=f"/admin/orders/{imp_order.number}",
                        entity_id=str(imp_order.id),
                        background=background,
                    )

                if should_forward and imp_order.partner_fulfillment_status == "sent_to_implesia":
                    await dropship_routing_service.notify_partner_auto_forwarded(
                        db,
                        partner_user_id=owner_id,
                        order=imp_order,
                    )
                else:
                    await dropship_routing_service.notify_partner_pending_confirm(
                        db,
                        partner_user_id=owner_id,
                        order=imp_order,
                        guard_failure=effective_guard_failure,
                    )

        sub_numbers.append(created.number)
        primary_order_id = created.id
        primary_status = created.status
        primary_created_at = created.created_at
        combined_subtotal += created.customer_subtotal
        combined_shipping += created.shipping
        combined_total += created.customer_total

    if ext_specs:
        # Refresh profile, owner & external items after possible expire_all() above
        fresh_profile = await db.get(DropshipperProfile, profile_id)
        fresh_owner = await db.get(User, owner_id)
        assert fresh_profile is not None and fresh_owner is not None
        ext_pairs: list[tuple[DropshipperExternalProduct, int, int | None]] = []
        for ext_id, qty in ext_specs:
            reloaded = await db.get(DropshipperExternalProduct, ext_id)
            if reloaded is None:
                raise UnprocessableError("External product no longer available")
            ext_pairs.append((reloaded, qty, None))
        ext_order = await dropshipper_hybrid_service.create_partner_external_order(
            db,
            owner=fresh_owner,
            profile=fresh_profile,
            items=ext_pairs,
            customer_name=payload.customer_name,
            phone=payload.phone,
            district=payload.district,
            area=payload.area,
            address=payload.address,
            note=payload.note,
            delivery_zone=payload.delivery_zone,
        )
        if any((payload.utm_source, payload.utm_medium, payload.utm_campaign, payload.utm_content)):
            ext_order.utm_source = payload.utm_source
            ext_order.utm_medium = payload.utm_medium
            ext_order.utm_campaign = payload.utm_campaign
            ext_order.utm_content = payload.utm_content
            await db.commit()
        sub_numbers.append(ext_order.number)
        if primary_order_id is None:
            primary_order_id = ext_order.id
            primary_status = ext_order.status
            primary_created_at = ext_order.created_at
        combined_subtotal += ext_order.subtotal
        combined_shipping += ext_order.shipping
        combined_total += ext_order.total

    primary_number = sub_numbers[0]
    await dropshipper_hybrid_service.mark_incomplete_converted(
        db,
        store_id=store_id,
        phone=payload.phone,
        order_number=primary_number,
    )

    event_id = purchase_event_id(primary_number)
    if (
        background is not None
        and primary_order_id is not None
        and pixel_id
        and capi_token
        and capi_token.strip()
    ):
        from app.services import dropship_subscription_service

        capi_feats = await dropship_subscription_service.get_cached_store_plan_features(
            db, store_id, owner_id
        )
        if capi_feats.allow_capi_and_gtm:
            loaded_order = (
                await db.execute(
                    select(Order)
                    .options(selectinload(Order.items))
                    .where(Order.id == primary_order_id)
                )
            ).scalar_one_or_none()
            if loaded_order is not None:
                meta_capi.schedule_custom_purchase(
                    background,
                    loaded_order,
                    payload.tracking,
                    pixel_id=pixel_id,
                    access_token=capi_token,
                    test_event_code=test_event_code,
                    client_ip=client_ip,
                    user_agent=user_agent,
                )

    return PublicStoreOrderCreateResponse(
        order_number=primary_number,
        sub_order_numbers=sub_numbers,
        analytics_event_id=event_id,
        status=primary_status,
        subtotal=combined_subtotal,
        shipping=combined_shipping,
        total=combined_total,
        created_at=primary_created_at,
    )
