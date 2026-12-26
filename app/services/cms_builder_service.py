from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.models.cms_builder import CmsCustomPage, CmsRevision, HomeLayoutConfig
from app.schemas.cms_builder import (
    CmsRevisionSummary,
    CustomPageCreate,
    CustomPageDetail,
    CustomPagePublic,
    CustomPageSection,
    CustomPageSummary,
    CustomPageWrite,
    DraftEnvelopeResponse,
    HomeLayoutAdminResponse,
    HomeLayoutPublicResponse,
    HomeLayoutSection,
    HomeLayoutWrite,
)

HOME_LAYOUT_SLUG = "main"
TARGET_HEADER = "site_header"
TARGET_FOOTER = "site_footer"
TARGET_HOME_LAYOUT = "home_layout"

_HOME_SECTIONS_ADAPTER = TypeAdapter(list[HomeLayoutSection])
_PAGE_SECTIONS_ADAPTER = TypeAdapter(list[CustomPageSection])

DEFAULT_HOME_SECTIONS: list[dict[str, Any]] = [
    {"id": "hero", "key": "hero", "label": "Hero Slider", "label_bn": "হিরো ব্যানার", "enabled": True},
    {
        "id": "category_grid",
        "key": "category_grid",
        "label": "Categories Grid",
        "label_bn": "ক্যাটাগরি গ্রিড",
        "enabled": True,
    },
    {
        "id": "dual_strip",
        "key": "dual_strip",
        "label": "Shop / Dropship Dual Strip",
        "label_bn": "শপ ও ড্রপশিপিং ব্যানার",
        "enabled": True,
    },
    {
        "id": "trending",
        "key": "trending",
        "label": "Trending Products",
        "label_bn": "ট্রেন্ডিং পণ্য",
        "enabled": True,
    },
    {
        "id": "trust",
        "key": "trust",
        "label": "Trust Benefits",
        "label_bn": "বিশ্বস্ততা ব্যাজ",
        "enabled": True,
    },
    {
        "id": "showcase",
        "key": "showcase",
        "label": "Category Showcase",
        "label_bn": "ক্যাটাগরি শোকেস",
        "enabled": True,
    },
    {
        "id": "featured",
        "key": "featured",
        "label": "Featured Products",
        "label_bn": "ফিচার্ড পণ্য",
        "enabled": True,
    },
    {
        "id": "promo",
        "key": "promo",
        "label": "Promo Banner",
        "label_bn": "প্রোমো ব্যানার",
        "enabled": True,
    },
    {
        "id": "media",
        "key": "media",
        "label": "Video / Media Block",
        "label_bn": "ভিডিও ও মিডিয়া",
        "enabled": True,
    },
    {
        "id": "reviews",
        "key": "reviews",
        "label": "Customer Reviews",
        "label_bn": "কাস্টমার রিভিউ",
        "enabled": True,
    },
    {
        "id": "faq",
        "key": "faq",
        "label": "Homepage FAQ",
        "label_bn": "সাধারণ প্রশ্নোত্তর",
        "enabled": True,
    },
    {
        "id": "newsletter",
        "key": "newsletter",
        "label": "Newsletter",
        "label_bn": "নিউজলেটার",
        "enabled": True,
    },
]


def _default_home_sections() -> list[HomeLayoutSection]:
    return _HOME_SECTIONS_ADAPTER.validate_python(copy.deepcopy(DEFAULT_HOME_SECTIONS))


def _revision_to_summary(row: CmsRevision) -> CmsRevisionSummary:
    return CmsRevisionSummary(
        id=row.id,
        target_key=row.target_key,
        version_number=row.version_number,
        status=row.status,
        note=row.note,
        created_by_id=row.created_by_id,
        created_at=row.created_at,
        payload=row.payload if isinstance(row.payload, dict) else {},
    )


async def record_revision(
    db: AsyncSession,
    *,
    target_key: str,
    status: str,
    payload: dict[str, Any],
    note: str = "",
    actor_id: UUID | None = None,
) -> CmsRevision:
    max_ver = await db.scalar(
        select(func.max(CmsRevision.version_number)).where(CmsRevision.target_key == target_key)
    )
    next_ver = int(max_ver or 0) + 1
    rev = CmsRevision(
        target_key=target_key,
        version_number=next_ver,
        status=status,
        payload=payload,
        note=note.strip()[:240],
        created_by_id=actor_id,
    )
    db.add(rev)
    await db.commit()
    await db.refresh(rev)
    return rev


async def list_revisions(
    db: AsyncSession, target_key: str, *, limit: int = 25
) -> list[CmsRevisionSummary]:
    rows = (
        await db.scalars(
            select(CmsRevision)
            .where(CmsRevision.target_key == target_key)
            .order_by(desc(CmsRevision.version_number))
            .limit(limit)
        )
    ).all()
    return [_revision_to_summary(r) for r in rows]


async def get_draft_envelope(db: AsyncSession, target_key: str) -> DraftEnvelopeResponse:
    revisions = await list_revisions(db, target_key, limit=25)
    latest = revisions[0] if revisions else None
    has_draft = latest is not None and latest.status == "draft"
    return DraftEnvelopeResponse(
        target_key=target_key,
        has_draft=has_draft,
        draft=latest.payload if has_draft and latest else None,
        revisions=revisions,
    )


async def get_revision_or_404(
    db: AsyncSession, target_key: str, revision_id: UUID
) -> CmsRevision:
    row = await db.scalar(
        select(CmsRevision).where(
            CmsRevision.id == revision_id,
            CmsRevision.target_key == target_key,
        )
    )
    if row is None:
        raise NotFoundError("Revision not found.")
    return row


# ---------------------------------------------------------------------------
# Homepage Layout & Section Builder
# ---------------------------------------------------------------------------


def _parse_home_sections(raw: Any) -> list[HomeLayoutSection]:
    if not raw or not isinstance(raw, list):
        return _default_home_sections()
    try:
        parsed = _HOME_SECTIONS_ADAPTER.validate_python(raw)
        return parsed if parsed else _default_home_sections()
    except ValidationError:
        return _default_home_sections()


async def _get_home_layout_row(db: AsyncSession) -> HomeLayoutConfig | None:
    return await db.scalar(
        select(HomeLayoutConfig).where(HomeLayoutConfig.slug == HOME_LAYOUT_SLUG)
    )


async def get_home_layout_public(db: AsyncSession) -> HomeLayoutPublicResponse:
    row = await _get_home_layout_row(db)
    if row is None or not row.published_sections:
        return HomeLayoutPublicResponse(sections=_default_home_sections(), is_default=True)
    return HomeLayoutPublicResponse(
        sections=_parse_home_sections(row.published_sections),
        is_default=False,
    )


async def get_home_layout_admin(db: AsyncSession) -> HomeLayoutAdminResponse:
    row = await _get_home_layout_row(db)
    published = (
        _parse_home_sections(row.published_sections)
        if row and row.published_sections
        else _default_home_sections()
    )
    draft = _parse_home_sections(row.draft_sections) if row and row.draft_sections else None
    revisions = await list_revisions(db, TARGET_HOME_LAYOUT, limit=25)
    return HomeLayoutAdminResponse(
        published=published,
        draft=draft,
        has_draft=draft is not None,
        revisions=revisions,
    )


async def save_home_layout_draft(
    db: AsyncSession, payload: HomeLayoutWrite, *, actor_id: UUID | None = None
) -> HomeLayoutAdminResponse:
    row = await _get_home_layout_row(db)
    sections_json = [s.model_dump(mode="json") for s in payload.sections]
    if row is None:
        row = HomeLayoutConfig(
            slug=HOME_LAYOUT_SLUG,
            published_sections=[],
            draft_sections=sections_json,
        )
        db.add(row)
    else:
        row.draft_sections = sections_json
    await db.commit()
    await record_revision(
        db,
        target_key=TARGET_HOME_LAYOUT,
        status="draft",
        payload={"sections": sections_json},
        note=payload.note or "Saved homepage layout draft",
        actor_id=actor_id,
    )
    return await get_home_layout_admin(db)


async def publish_home_layout(
    db: AsyncSession,
    payload: HomeLayoutWrite | None = None,
    *,
    note: str = "",
    actor_id: UUID | None = None,
) -> HomeLayoutAdminResponse:
    row = await _get_home_layout_row(db)
    if payload is not None:
        sections_json = [s.model_dump(mode="json") for s in payload.sections]
        final_note = payload.note or note or "Published homepage layout"
    elif row is not None and row.draft_sections:
        sections_json = row.draft_sections
        final_note = note or "Published homepage draft"
    else:
        sections_json = [s.model_dump(mode="json") for s in _default_home_sections()]
        final_note = note or "Published default homepage layout"

    if row is None:
        row = HomeLayoutConfig(
            slug=HOME_LAYOUT_SLUG,
            published_sections=sections_json,
            draft_sections=None,
        )
        db.add(row)
    else:
        row.published_sections = sections_json
        row.draft_sections = None
    await db.commit()
    await record_revision(
        db,
        target_key=TARGET_HOME_LAYOUT,
        status="published",
        payload={"sections": sections_json},
        note=final_note,
        actor_id=actor_id,
    )
    return await get_home_layout_admin(db)


async def restore_home_layout_revision(
    db: AsyncSession, revision_id: UUID, *, actor_id: UUID | None = None
) -> HomeLayoutAdminResponse:
    rev = await get_revision_or_404(db, TARGET_HOME_LAYOUT, revision_id)
    sections = _parse_home_sections(rev.payload.get("sections"))
    sections_json = [s.model_dump(mode="json") for s in sections]
    row = await _get_home_layout_row(db)
    if row is None:
        row = HomeLayoutConfig(
            slug=HOME_LAYOUT_SLUG,
            published_sections=[],
            draft_sections=sections_json,
        )
        db.add(row)
    else:
        row.draft_sections = sections_json
    await db.commit()
    await record_revision(
        db,
        target_key=TARGET_HOME_LAYOUT,
        status="draft",
        payload={"sections": sections_json},
        note=f"Restored revision v{rev.version_number} into draft",
        actor_id=actor_id,
    )
    return await get_home_layout_admin(db)


# ---------------------------------------------------------------------------
# Dynamic Custom CMS Pages
# ---------------------------------------------------------------------------


def _page_target_key(page_id: UUID) -> str:
    return f"page:{page_id}"


def _parse_page_sections(raw: Any) -> list[CustomPageSection]:
    if not raw or not isinstance(raw, list):
        return []
    try:
        return _PAGE_SECTIONS_ADAPTER.validate_python(raw)
    except ValidationError:
        return []


def _page_snapshot(page: CmsCustomPage) -> dict[str, Any]:
    return {
        "slug": page.slug,
        "title": page.title,
        "title_bn": page.title_bn,
        "seo_title": page.seo_title,
        "seo_description": page.seo_description,
        "og_image_url": page.og_image_url,
        "sections": page.sections,
    }


def _page_to_summary(page: CmsCustomPage) -> CustomPageSummary:
    return CustomPageSummary(
        id=page.id,
        slug=page.slug,
        title=page.title,
        title_bn=page.title_bn,
        status=page.status,
        has_draft=page.draft_payload is not None,
        seo_title=page.seo_title,
        seo_description=page.seo_description,
        section_count=len(page.sections or []),
        published_at=page.published_at,
        updated_at=page.updated_at,
    )


async def _page_to_detail(db: AsyncSession, page: CmsCustomPage) -> CustomPageDetail:
    revisions = await list_revisions(db, _page_target_key(page.id), limit=20)
    return CustomPageDetail(
        id=page.id,
        slug=page.slug,
        title=page.title,
        title_bn=page.title_bn,
        status=page.status,
        seo_title=page.seo_title,
        seo_description=page.seo_description,
        og_image_url=page.og_image_url,
        sections=_parse_page_sections(page.sections),
        draft_payload=page.draft_payload,
        has_draft=page.draft_payload is not None,
        published_at=page.published_at,
        created_at=page.created_at,
        updated_at=page.updated_at,
        revisions=revisions,
    )


async def list_custom_pages(db: AsyncSession) -> list[CustomPageSummary]:
    rows = (
        await db.scalars(select(CmsCustomPage).order_by(desc(CmsCustomPage.updated_at)))
    ).all()
    return [_page_to_summary(r) for r in rows]


async def create_custom_page(
    db: AsyncSession, payload: CustomPageCreate, *, actor_id: UUID | None = None
) -> CustomPageDetail:
    existing = await db.scalar(select(CmsCustomPage).where(CmsCustomPage.slug == payload.slug))
    if existing is not None:
        raise ConflictError(f"A page with slug '{payload.slug}' already exists.")
    sections_json = [s.model_dump(mode="json") for s in payload.sections]
    page = CmsCustomPage(
        slug=payload.slug,
        title=payload.title,
        title_bn=payload.title_bn,
        status="draft",
        seo_title=payload.seo_title,
        seo_description=payload.seo_description,
        og_image_url=payload.og_image_url,
        sections=sections_json,
        draft_payload={
            "slug": payload.slug,
            "title": payload.title,
            "title_bn": payload.title_bn,
            "seo_title": payload.seo_title,
            "seo_description": payload.seo_description,
            "og_image_url": payload.og_image_url,
            "sections": sections_json,
        },
    )
    db.add(page)
    await db.commit()
    await db.refresh(page)
    await record_revision(
        db,
        target_key=_page_target_key(page.id),
        status="draft",
        payload=_page_snapshot(page),
        note="Created custom CMS page draft",
        actor_id=actor_id,
    )
    return await _page_to_detail(db, page)


async def _get_page_or_404(db: AsyncSession, page_id: UUID) -> CmsCustomPage:
    page = await db.scalar(select(CmsCustomPage).where(CmsCustomPage.id == page_id))
    if page is None:
        raise NotFoundError("Custom page not found.")
    return page


async def get_custom_page_admin(db: AsyncSession, page_id: UUID) -> CustomPageDetail:
    page = await _get_page_or_404(db, page_id)
    return await _page_to_detail(db, page)


async def save_custom_page_draft(
    db: AsyncSession, page_id: UUID, payload: CustomPageWrite, *, actor_id: UUID | None = None
) -> CustomPageDetail:
    page = await _get_page_or_404(db, page_id)
    target_slug = payload.slug or page.slug
    if target_slug != page.slug:
        conflict = await db.scalar(
            select(CmsCustomPage).where(
                CmsCustomPage.slug == target_slug,
                CmsCustomPage.id != page.id,
            )
        )
        if conflict is not None:
            raise ConflictError(f"A page with slug '{target_slug}' already exists.")

    sections_json = [s.model_dump(mode="json") for s in payload.sections]
    draft_dict: dict[str, Any] = {
        "slug": target_slug,
        "title": payload.title,
        "title_bn": payload.title_bn,
        "seo_title": payload.seo_title,
        "seo_description": payload.seo_description,
        "og_image_url": payload.og_image_url,
        "sections": sections_json,
    }
    page.draft_payload = draft_dict
    # If page has never been published yet, also keep top-level fields synced for list display
    if page.status != "published":
        page.slug = target_slug
        page.title = payload.title
        page.title_bn = payload.title_bn
        page.seo_title = payload.seo_title
        page.seo_description = payload.seo_description
        page.og_image_url = payload.og_image_url
        page.sections = sections_json
    await db.commit()
    await db.refresh(page)
    await record_revision(
        db,
        target_key=_page_target_key(page.id),
        status="draft",
        payload=draft_dict,
        note=payload.note or "Saved page draft",
        actor_id=actor_id,
    )
    return await _page_to_detail(db, page)


async def publish_custom_page(
    db: AsyncSession,
    page_id: UUID,
    payload: CustomPageWrite | None = None,
    *,
    note: str = "",
    actor_id: UUID | None = None,
) -> CustomPageDetail:
    page = await _get_page_or_404(db, page_id)
    if payload is not None:
        target_slug = payload.slug or page.slug
        if target_slug != page.slug:
            conflict = await db.scalar(
                select(CmsCustomPage).where(
                    CmsCustomPage.slug == target_slug,
                    CmsCustomPage.id != page.id,
                )
            )
            if conflict is not None:
                raise ConflictError(f"A page with slug '{target_slug}' already exists.")
        page.slug = target_slug
        page.title = payload.title
        page.title_bn = payload.title_bn
        page.seo_title = payload.seo_title
        page.seo_description = payload.seo_description
        page.og_image_url = payload.og_image_url
        page.sections = [s.model_dump(mode="json") for s in payload.sections]
        final_note = payload.note or note or "Published custom page"
    elif page.draft_payload:
        d = page.draft_payload
        target_slug = str(d.get("slug") or page.slug)
        if target_slug != page.slug:
            conflict = await db.scalar(
                select(CmsCustomPage).where(
                    CmsCustomPage.slug == target_slug,
                    CmsCustomPage.id != page.id,
                )
            )
            if conflict is not None:
                raise ConflictError(f"A page with slug '{target_slug}' already exists.")
        page.slug = target_slug
        page.title = str(d.get("title") or page.title)
        page.title_bn = str(d.get("title_bn") or "")
        page.seo_title = str(d.get("seo_title") or "")
        page.seo_description = str(d.get("seo_description") or "")
        page.og_image_url = str(d.get("og_image_url") or "")
        raw_secs = d.get("sections")
        if isinstance(raw_secs, list):
            page.sections = raw_secs
        final_note = note or "Published page draft"
    else:
        final_note = note or "Published custom page"

    page.status = "published"
    page.draft_payload = None
    page.published_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(page)
    await record_revision(
        db,
        target_key=_page_target_key(page.id),
        status="published",
        payload=_page_snapshot(page),
        note=final_note,
        actor_id=actor_id,
    )
    return await _page_to_detail(db, page)


async def unpublish_custom_page(
    db: AsyncSession, page_id: UUID, *, actor_id: UUID | None = None
) -> CustomPageDetail:
    page = await _get_page_or_404(db, page_id)
    page.status = "draft"
    await db.commit()
    await db.refresh(page)
    await record_revision(
        db,
        target_key=_page_target_key(page.id),
        status="draft",
        payload=_page_snapshot(page),
        note="Unpublished custom page",
        actor_id=actor_id,
    )
    return await _page_to_detail(db, page)


async def delete_custom_page(db: AsyncSession, page_id: UUID) -> None:
    page = await _get_page_or_404(db, page_id)
    await db.delete(page)
    await db.commit()


async def restore_custom_page_revision(
    db: AsyncSession, page_id: UUID, revision_id: UUID, *, actor_id: UUID | None = None
) -> CustomPageDetail:
    page = await _get_page_or_404(db, page_id)
    rev = await get_revision_or_404(db, _page_target_key(page.id), revision_id)
    page.draft_payload = copy.deepcopy(rev.payload)
    await db.commit()
    await db.refresh(page)
    await record_revision(
        db,
        target_key=_page_target_key(page.id),
        status="draft",
        payload=copy.deepcopy(rev.payload),
        note=f"Restored revision v{rev.version_number} into draft",
        actor_id=actor_id,
    )
    return await _page_to_detail(db, page)


async def get_custom_page_public(db: AsyncSession, slug: str) -> CustomPagePublic:
    cleaned = slug.strip().lower()
    page = await db.scalar(
        select(CmsCustomPage).where(
            CmsCustomPage.slug == cleaned,
            CmsCustomPage.status == "published",
        )
    )
    if page is None:
        raise NotFoundError("Page not found.")
    enabled_sections = [s for s in _parse_page_sections(page.sections) if s.enabled]
    return CustomPagePublic(
        slug=page.slug,
        title=page.title,
        title_bn=page.title_bn,
        seo_title=page.seo_title or page.title,
        seo_description=page.seo_description,
        og_image_url=page.og_image_url,
        sections=enabled_sections,
        published_at=page.published_at,
    )
