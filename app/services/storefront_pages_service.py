"""Phase 12 (Template Phase 5): Storefront pages, link targets, and contact inquiries."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    UnprocessableError,
)
from app.models.dropshipper_store import DropshipperStore
from app.models.storefront_engine import StorePage, StorePageType
from app.models.storefront_inquiry import StorefrontContactInquiry
from app.models.user import User
from app.services import storefront_engine_service as engine_svc

RESERVED_PAGE_SLUGS: frozenset[str] = frozenset(
    {
        "home",
        "about",
        "contact",
        "faqs",
        "faq",
        "policies",
        "policy",
        "products",
        "product",
        "checkout",
        "cart",
        "order-status",
        "warranty-claim",
        "p",
        "lp",
        "admin",
        "api",
        "login",
        "register",
        "search",
        "sitemap",
    }
)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")


class CustomPageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=3, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    seo_title: str = Field(default="", max_length=160)
    seo_description: str = Field(default="", max_length=320)
    enabled: bool = True


class StorefrontContactCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sender_name: str = Field(min_length=2, max_length=120)
    sender_phone: str = Field(default="", max_length=32)
    sender_email: str = Field(default="", max_length=200)
    message: str = Field(min_length=5, max_length=1500)
    turnstile_token: str | None = Field(default=None, max_length=2048)


class StorefrontInquiryRead(BaseModel):
    id: str
    sender_name: str
    sender_phone: str
    sender_email: str
    message: str
    is_read: bool
    created_at: datetime


class LinkTargetItem(BaseModel):
    kind: str
    value: str
    label_bn: str
    label_en: str
    group: str


async def create_custom_page(
    db: AsyncSession,
    user: User,
    payload: CustomPageCreateRequest,
) -> engine_svc.StoreVersionDetailRead:
    """Create a custom page in the partner's draft (Business plan only, backend-enforced)."""
    from app.core.exceptions import PlanLimitError

    ent = await engine_svc.resolve_storefront_entitlements(db, user.id)
    if not ent.allow_multi_page_templates and ent.max_custom_pages <= 0:
        raise PlanLimitError(
            "Custom pages require the Business plan.",
            message_bn="কাস্টম পেজ তৈরি করতে Business প্ল্যানে আপগ্রেড করুন।",
            required_plan="business",
            current_plan=ent.plan_slug,
            limit=0,
        )

    slug = payload.slug.strip().lower()
    if not _SLUG_RE.match(slug) or slug in RESERVED_PAGE_SLUGS:
        raise UnprocessableError(
            f"Page slug '{slug}' is invalid or reserved.",
            code="invalid_page_slug",
            message_bn=f"পেজ স্লাগ '{slug}' অবৈধ অথবা সংরক্ষিত।",
        )

    store = await engine_svc._get_partner_store(db, user)
    draft = await engine_svc._get_or_create_draft(db, store, user.id)

    page_key = f"custom_{slug.replace('-', '_')}"[:64]
    path = f"/p/{slug}"
    existing = await db.scalar(
        select(StorePage).where(
            StorePage.version_id == draft.id,
            (StorePage.page_key == page_key) | (StorePage.path == path),
        )
    )
    if existing is not None:
        raise ConflictError(
            f"A page with slug '{slug}' already exists.",
            code="duplicate_page_slug",
            message_bn=f"'{slug}' স্লাগ দিয়ে ইতিমধ্যেই একটি পেজ রয়েছে।",
        )

    from app.services import dropship_subscription_service

    # A-22: Serialize concurrent custom page creates per partner on the profile row lock.
    await dropship_subscription_service._lock_profile(db, user.id)
    current_custom_count = len(
        (
            await db.scalars(
                select(StorePage).where(
                    StorePage.version_id == draft.id,
                    StorePage.page_type == StorePageType.CUSTOM.value,
                )
            )
        ).all()
    )
    if ent.max_custom_pages is not None and current_custom_count >= ent.max_custom_pages:
        raise PlanLimitError(
            f"Your plan allows up to {ent.max_custom_pages} custom pages.",
            message_bn=f"আপনার প্ল্যানে সর্বোচ্চ {ent.max_custom_pages}টি কাস্টম পেজ তৈরি করা যাবে।",
            required_plan="business",
            current_plan=ent.plan_slug,
            limit=ent.max_custom_pages,
        )

    db.add(
        StorePage(
            version_id=draft.id,
            page_key=page_key,
            page_type=StorePageType.CUSTOM.value,
            path=path,
            title=payload.title.strip()[:160],
            enabled=payload.enabled,
            sort_order=100 + current_custom_count,
            seo_config={
                "title": payload.seo_title.strip()[:160],
                "description": payload.seo_description.strip()[:320],
            },
            sections=[
                {
                    "id": "custom_body",
                    "type": "rich_text",
                    "variant": "default",
                    "enabled": True,
                    "settings": {
                        "title": payload.title.strip()[:120],
                        "body_html": f"<p>{payload.title.strip()}</p>",
                    },
                    "blocks": [],
                }
            ],
        )
    )
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(draft)
    return await engine_svc._load_version_detail(db, draft)


async def delete_custom_page(
    db: AsyncSession,
    user: User,
    page_key: str,
) -> engine_svc.StoreVersionDetailRead:
    store = await engine_svc._get_partner_store(db, user)
    draft = await engine_svc._get_or_create_draft(db, store, user.id)
    page = await db.scalar(
        select(StorePage).where(
            StorePage.version_id == draft.id,
            StorePage.page_key == page_key.strip(),
        )
    )
    if page is None:
        raise NotFoundError("Page not found.")
    if page.page_type != StorePageType.CUSTOM.value:
        raise UnprocessableError("Built-in store pages cannot be deleted; disable them instead.")

    await db.delete(page)
    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    await db.refresh(draft)
    return await engine_svc._load_version_detail(db, draft)


async def list_link_targets(db: AsyncSession, user: User) -> list[LinkTargetItem]:
    """Return typed link picker targets: system pages + store pages (always fresh)."""
    store = await engine_svc._get_partner_store(db, user)
    draft = await engine_svc._get_or_create_draft(db, store, user.id)
    pages = (
        await db.scalars(
            select(StorePage)
            .where(StorePage.version_id == draft.id)
            .order_by(StorePage.sort_order.asc(), StorePage.page_key.asc())
        )
    ).all()

    targets: list[LinkTargetItem] = [
        LinkTargetItem(
            kind="page_ref",
            value="/",
            label_bn="হোম পেজ",
            label_en="Home",
            group="system",
        ),
        LinkTargetItem(
            kind="page_ref",
            value="/products",
            label_bn="সকল পণ্য",
            label_en="All Products",
            group="system",
        ),
        LinkTargetItem(
            kind="page_ref",
            value="/order-status",
            label_bn="অর্ডার ট্র্যাক করুন",
            label_en="Track Order",
            group="system",
        ),
        LinkTargetItem(
            kind="page_ref",
            value="/warranty-claim",
            label_bn="ওয়ারেন্টি ক্লেইম",
            label_en="Warranty Claim",
            group="system",
        ),
        LinkTargetItem(
            kind="page_ref",
            value="/checkout",
            label_bn="চেকআউট / কার্ট",
            label_en="Cart / Checkout",
            group="system",
        ),
    ]
    seen_paths = {t.value for t in targets}
    for p in pages:
        if not p.enabled or p.path in seen_paths:
            continue
        seen_paths.add(p.path)
        targets.append(
            LinkTargetItem(
                kind="page_ref",
                value=p.path,
                label_bn=p.title,
                label_en=p.title,
                group="custom" if p.page_type == StorePageType.CUSTOM.value else "page",
            )
        )
    return targets


async def submit_public_contact_inquiry(
    db: AsyncSession,
    slug: str,
    payload: StorefrontContactCreateRequest,
) -> dict[str, Any]:
    norm_slug = slug.strip().lower()
    store = await db.scalar(
        select(DropshipperStore).where(
            DropshipperStore.slug == norm_slug,
            DropshipperStore.is_published.is_(True),
        )
    )
    if store is None:
        raise NotFoundError(
            "This store is currently unavailable.",
            code="store_not_found",
            message_bn="এই স্টোরটি বর্তমানে উপলব্ধ নয়।",
        )

    inquiry = StorefrontContactInquiry(
        store_id=store.id,
        dropshipper_id=store.dropshipper_id,
        sender_name=payload.sender_name.strip(),
        sender_phone=payload.sender_phone.strip(),
        sender_email=payload.sender_email.strip(),
        message=payload.message.strip(),
    )
    db.add(inquiry)
    await db.commit()
    await db.refresh(inquiry)
    return {
        "id": str(inquiry.id),
        "status": "received",
        "message_bn": "আপনার বার্তাটি সফলভাবে পাঠানো হয়েছে। শীঘ্রই যোগাযোগ করা হবে।",
    }


async def list_partner_inquiries(
    db: AsyncSession,
    user: User,
) -> list[StorefrontInquiryRead]:
    rows = (
        await db.scalars(
            select(StorefrontContactInquiry)
            .where(StorefrontContactInquiry.dropshipper_id == user.id)
            .order_by(StorefrontContactInquiry.created_at.desc())
            .limit(100)
        )
    ).all()
    return [
        StorefrontInquiryRead(
            id=str(r.id),
            sender_name=r.sender_name,
            sender_phone=r.sender_phone,
            sender_email=r.sender_email,
            message=r.message,
            is_read=r.is_read,
            created_at=r.created_at,
        )
        for r in rows
    ]


async def mark_partner_inquiry_read(
    db: AsyncSession,
    user: User,
    inquiry_id: uuid.UUID,
) -> StorefrontInquiryRead:
    row = await db.scalar(
        select(StorefrontContactInquiry).where(
            StorefrontContactInquiry.id == inquiry_id,
            StorefrontContactInquiry.dropshipper_id == user.id,
        )
    )
    if row is None:
        raise NotFoundError("Inquiry not found.")
    row.is_read = True
    await db.commit()
    await db.refresh(row)
    return StorefrontInquiryRead(
        id=str(row.id),
        sender_name=row.sender_name,
        sender_phone=row.sender_phone,
        sender_email=row.sender_email,
        message=row.message,
        is_read=row.is_read,
        created_at=row.created_at,
    )
