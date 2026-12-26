"""Service layer for Dropshipper Funnels (plan-gated) and Storefront Lead Capture."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
)
from app.core.exceptions import (
    PermissionDeniedError as ForbiddenError,
)
from app.core.exceptions import (
    UnprocessableError as ValidationError,
)
from app.models.dropshipper_funnel import DropshipperFunnel, StorefrontNewsletterSubscriber
from app.models.dropshipper_hybrid import DropshipperExternalProduct
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.product import Product
from app.schemas.dropshipper_funnel import (
    FunnelConfigPayload,
    FunnelCreateRequest,
    FunnelListResponse,
    FunnelRead,
    FunnelUpdateRequest,
    PublicFunnelRead,
    StorefrontNewsletterSubscribeRequest,
    StorefrontNewsletterSubscribeResponse,
    StorefrontNewsletterSubscriberListResponse,
    StorefrontNewsletterSubscriberRead,
)
from app.services import dropship_subscription_service, dropshipper_store_service

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(value: str) -> str:
    cleaned = _SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return (cleaned or "funnel")[:72]


def _to_funnel_read(row: DropshipperFunnel, store_slug: str) -> FunnelRead:
    cfg = FunnelConfigPayload.model_validate(row.config_json or {})
    status_val = "published" if row.status == "published" else "draft"
    src_val = "external" if row.product_source_type == "external" else "implesia"
    return FunnelRead(
        id=row.id,
        store_id=row.store_id,
        dropshipper_id=row.dropshipper_id,
        slug=row.slug,
        title=row.title,
        status=status_val,
        product_id=row.product_id,
        product_source_type=src_val,
        config=cfg,
        public_path=f"/s/{store_slug}/f/{row.slug}",
        published_at=row.published_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _ensure_partner_store(db: AsyncSession, dropshipper_id: uuid.UUID) -> DropshipperStore:
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == dropshipper_id)
    )
    if store is None:
        from app.models.user import User

        user = await db.get(User, dropshipper_id)
        if user is None:
            raise NotFoundError("Partner not found.")
        await dropshipper_store_service.get_my_store(db, user)
        store = await db.scalar(
            select(DropshipperStore).where(DropshipperStore.dropshipper_id == dropshipper_id)
        )
        if store is None:
            raise NotFoundError("Partner store not found.")
    return store


async def _get_funnel_entitlement(
    db: AsyncSession, dropshipper_id: uuid.UUID
) -> tuple[bool, int | None, str]:
    eff = await dropship_subscription_service.resolve_effective_plan(db, dropshipper_id)
    allow = bool(eff.plan.allow_landing_funnel)
    max_pages = eff.plan.max_landing_pages
    if not allow:
        max_pages = 0
    return allow, max_pages, eff.plan.slug


async def _validate_bound_product(
    db: AsyncSession,
    *,
    store_id: uuid.UUID,
    dropshipper_id: uuid.UUID,
    product_id: uuid.UUID,
    source_type: str,
) -> None:
    if source_type == "external":
        ext = await db.scalar(
            select(DropshipperExternalProduct).where(
                DropshipperExternalProduct.id == product_id,
                DropshipperExternalProduct.dropshipper_id == dropshipper_id,
            )
        )
        if ext is None:
            raise ValidationError(
                "Selected external product was not found in your store.",
                code="funnel_product_not_found",
            )
        return

    sp = await db.scalar(
        select(DropshipperStoreProduct).where(
            DropshipperStoreProduct.store_id == store_id,
            DropshipperStoreProduct.product_id == product_id,
        )
    )
    if sp is None:
        raise ValidationError(
            "Selected product must be added to your store products first.",
            code="funnel_product_not_in_store",
        )


async def _unique_slug(
    db: AsyncSession,
    *,
    store_id: uuid.UUID,
    base_slug: str,
    exclude_id: uuid.UUID | None = None,
) -> str:
    candidate = _slugify(base_slug)
    suffix = 1
    while True:
        q = select(DropshipperFunnel.id).where(
            DropshipperFunnel.store_id == store_id,
            DropshipperFunnel.slug == candidate,
        )
        if exclude_id is not None:
            q = q.where(DropshipperFunnel.id != exclude_id)
        existing = await db.scalar(q)
        if existing is None:
            return candidate
        suffix += 1
        candidate = f"{_slugify(base_slug)[:65]}-{suffix}"


async def list_funnels(db: AsyncSession, dropshipper_id: uuid.UUID) -> FunnelListResponse:
    store = await _ensure_partner_store(db, dropshipper_id)
    allow, max_pages, plan_slug = await _get_funnel_entitlement(db, dropshipper_id)
    rows = list(
        (
            await db.scalars(
                select(DropshipperFunnel)
                .where(DropshipperFunnel.store_id == store.id)
                .order_by(DropshipperFunnel.updated_at.desc(), DropshipperFunnel.created_at.desc())
            )
        ).all()
    )
    total = len(rows)
    remaining: int | None = None if max_pages is None else max(0, max_pages - total)
    return FunnelListResponse(
        items=[_to_funnel_read(r, store.slug) for r in rows],
        total=total,
        allow_landing_funnel=allow,
        max_landing_pages=max_pages,
        remaining=remaining,
        plan_slug=plan_slug,
        store_slug=store.slug,
    )


async def get_funnel(
    db: AsyncSession, dropshipper_id: uuid.UUID, funnel_id: uuid.UUID
) -> FunnelRead:
    store = await _ensure_partner_store(db, dropshipper_id)
    row = await db.scalar(
        select(DropshipperFunnel).where(
            DropshipperFunnel.id == funnel_id,
            DropshipperFunnel.store_id == store.id,
        )
    )
    if row is None:
        raise NotFoundError("Funnel not found.")
    return _to_funnel_read(row, store.slug)


async def create_funnel(
    db: AsyncSession, dropshipper_id: uuid.UUID, payload: FunnelCreateRequest
) -> FunnelRead:
    store = await _ensure_partner_store(db, dropshipper_id)
    allow, max_pages, plan_slug = await _get_funnel_entitlement(db, dropshipper_id)
    if not allow:
        raise ForbiddenError(
            "Landing Funnels require the Growth or Business plan. Upgrade to create funnels.",
            code="plan_upgrade_required",
            details={"feature": "allow_landing_funnel", "plan_slug": plan_slug},
        )
    current_count = int(
        await db.scalar(
            select(func.count(DropshipperFunnel.id)).where(DropshipperFunnel.store_id == store.id)
        )
        or 0
    )
    if max_pages is not None and current_count >= max_pages:
        raise ForbiddenError(
            f"Your {plan_slug.title()} plan allows up to {max_pages} funnels. "
            "Upgrade to Business for unlimited funnels.",
            code="plan_limit_reached",
            details={"used": current_count, "limit": max_pages, "plan_slug": plan_slug},
        )

    if payload.product_id is not None:
        await _validate_bound_product(
            db,
            store_id=store.id,
            dropshipper_id=dropshipper_id,
            product_id=payload.product_id,
            source_type=payload.product_source_type,
        )
    if payload.status == "published" and payload.product_id is None:
        raise ValidationError(
            "Select a store product before publishing this funnel.",
            code="funnel_product_required",
        )

    slug = await _unique_slug(db, store_id=store.id, base_slug=payload.slug or payload.title)
    now = datetime.now(UTC)
    row = DropshipperFunnel(
        store_id=store.id,
        dropshipper_id=dropshipper_id,
        slug=slug,
        title=payload.title.strip(),
        status=payload.status,
        product_id=payload.product_id,
        product_source_type=payload.product_source_type,
        config_json=payload.config.model_dump(mode="json"),
        published_at=now if payload.status == "published" else None,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _to_funnel_read(row, store.slug)


async def update_funnel(
    db: AsyncSession,
    dropshipper_id: uuid.UUID,
    funnel_id: uuid.UUID,
    payload: FunnelUpdateRequest,
) -> FunnelRead:
    store = await _ensure_partner_store(db, dropshipper_id)
    row = await db.scalar(
        select(DropshipperFunnel).where(
            DropshipperFunnel.id == funnel_id,
            DropshipperFunnel.store_id == store.id,
        )
    )
    if row is None:
        raise NotFoundError("Funnel not found.")

    fields_set = payload.model_fields_set
    if "title" in fields_set and payload.title is not None:
        row.title = payload.title.strip()
    if "slug" in fields_set and payload.slug is not None:
        cleaned_slug = _slugify(payload.slug)
        dup = await db.scalar(
            select(DropshipperFunnel.id).where(
                DropshipperFunnel.store_id == store.id,
                DropshipperFunnel.slug == cleaned_slug,
                DropshipperFunnel.id != row.id,
            )
        )
        if dup is not None:
            raise ConflictError("Another funnel already uses this slug.", code="funnel_slug_taken")
        row.slug = cleaned_slug

    next_source = (
        payload.product_source_type
        if "product_source_type" in fields_set and payload.product_source_type is not None
        else row.product_source_type
    )
    next_product_id = payload.product_id if "product_id" in fields_set else row.product_id
    if next_product_id is not None and (
        "product_id" in fields_set or "product_source_type" in fields_set
    ):
        await _validate_bound_product(
            db,
            store_id=store.id,
            dropshipper_id=dropshipper_id,
            product_id=next_product_id,
            source_type=next_source,
        )
    row.product_id = next_product_id
    row.product_source_type = next_source

    if "config" in fields_set and payload.config is not None:
        row.config_json = payload.config.model_dump(mode="json")

    if "status" in fields_set and payload.status is not None:
        if payload.status == "published":
            allow, _, plan_slug = await _get_funnel_entitlement(db, dropshipper_id)
            if not allow:
                raise ForbiddenError(
                    "Landing Funnels require the Growth or Business plan.",
                    code="plan_upgrade_required",
                    details={"feature": "allow_landing_funnel", "plan_slug": plan_slug},
                )
            if row.product_id is None:
                raise ValidationError(
                    "Select a store product before publishing this funnel.",
                    code="funnel_product_required",
                )
            row.published_at = row.published_at or datetime.now(UTC)
        row.status = payload.status

    await db.commit()
    await db.refresh(row)
    return _to_funnel_read(row, store.slug)


async def delete_funnel(db: AsyncSession, dropshipper_id: uuid.UUID, funnel_id: uuid.UUID) -> None:
    store = await _ensure_partner_store(db, dropshipper_id)
    row = await db.scalar(
        select(DropshipperFunnel).where(
            DropshipperFunnel.id == funnel_id,
            DropshipperFunnel.store_id == store.id,
        )
    )
    if row is None:
        raise NotFoundError("Funnel not found.")
    await db.delete(row)
    await db.commit()


async def public_get_funnel(
    db: AsyncSession, *, store_slug: str, funnel_slug: str
) -> PublicFunnelRead:
    store_read = await dropshipper_store_service.public_get_store(db, store_slug)
    if not store_read.plan_features.allow_landing_funnel:
        raise NotFoundError("Landing funnel is not available for this store.")

    store_row = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.slug == store_read.slug)
    )
    if store_row is None:
        raise NotFoundError("Store not found.")

    funnel = await db.scalar(
        select(DropshipperFunnel).where(
            DropshipperFunnel.store_id == store_row.id,
            DropshipperFunnel.slug == funnel_slug.strip().lower(),
            DropshipperFunnel.status == "published",
        )
    )
    if funnel is None or funnel.product_id is None:
        raise NotFoundError("Funnel not found.")

    # Resolve bound product slug so we can reuse public_get_product cleanly
    product_slug: str | None = None
    if funnel.product_source_type == "external":
        ext = await db.scalar(
            select(DropshipperExternalProduct).where(
                DropshipperExternalProduct.id == funnel.product_id,
                DropshipperExternalProduct.dropshipper_id == store_row.dropshipper_id,
            )
        )
        if ext is not None:
            product_slug = ext.slug
    else:
        prod = await db.scalar(select(Product).where(Product.id == funnel.product_id))
        if prod is not None:
            product_slug = prod.slug

    if not product_slug:
        raise NotFoundError("Funnel product is no longer available.")

    product_read = await dropshipper_store_service.public_get_product(
        db, store_read.slug, product_slug
    )
    return PublicFunnelRead(
        funnel=_to_funnel_read(funnel, store_read.slug),
        store=store_read,
        product=product_read,
    )


async def public_subscribe_newsletter(
    db: AsyncSession,
    *,
    store_slug: str,
    payload: StorefrontNewsletterSubscribeRequest,
) -> StorefrontNewsletterSubscribeResponse:
    if not payload.email and not payload.phone:
        raise ValidationError(
            "Please enter an email address or phone number.",
            code="newsletter_contact_required",
        )
    store_read = await dropshipper_store_service.public_get_store(db, store_slug)
    store_row = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.slug == store_read.slug)
    )
    if store_row is None:
        raise NotFoundError("Store not found.")

    # Deduplicate silently if same email or phone already subscribed to this store
    if payload.email:
        existing = await db.scalar(
            select(StorefrontNewsletterSubscriber).where(
                StorefrontNewsletterSubscriber.store_id == store_row.id,
                StorefrontNewsletterSubscriber.email == payload.email,
            )
        )
        if existing is not None:
            return StorefrontNewsletterSubscribeResponse(
                subscribed=True,
                message="You are already subscribed!",
            )
    if payload.phone:
        existing_phone = await db.scalar(
            select(StorefrontNewsletterSubscriber).where(
                StorefrontNewsletterSubscriber.store_id == store_row.id,
                StorefrontNewsletterSubscriber.phone == payload.phone,
            )
        )
        if existing_phone is not None:
            return StorefrontNewsletterSubscribeResponse(
                subscribed=True,
                message="You are already subscribed!",
            )

    sub = StorefrontNewsletterSubscriber(
        store_id=store_row.id,
        dropshipper_id=store_row.dropshipper_id,
        name=payload.name.strip()[:120],
        email=payload.email,
        phone=payload.phone,
        source_page=(payload.source_page or "/").strip()[:120],
    )
    db.add(sub)
    await db.commit()
    return StorefrontNewsletterSubscribeResponse(
        subscribed=True,
        message="Successfully subscribed!",
    )


async def list_newsletter_subscribers(
    db: AsyncSession, dropshipper_id: uuid.UUID
) -> StorefrontNewsletterSubscriberListResponse:
    store = await _ensure_partner_store(db, dropshipper_id)
    rows = list(
        (
            await db.scalars(
                select(StorefrontNewsletterSubscriber)
                .where(StorefrontNewsletterSubscriber.store_id == store.id)
                .order_by(StorefrontNewsletterSubscriber.created_at.desc())
                .limit(200)
            )
        ).all()
    )
    return StorefrontNewsletterSubscriberListResponse(
        items=[
            StorefrontNewsletterSubscriberRead(
                id=r.id,
                name=r.name,
                email=r.email,
                phone=r.phone,
                source_page=r.source_page,
                created_at=r.created_at,
            )
            for r in rows
        ],
        total=len(rows),
    )
