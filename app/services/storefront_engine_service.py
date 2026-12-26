"""Storefront section engine: entitlements, draft/publish versions, templates, legacy mapper."""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.models.dropshipper_store import DropshipperStore
from app.models.storefront_engine import (
    StorePage,
    StorePageType,
    StoreTemplate,
    StoreTemplateTier,
    StoreVersion,
    StoreVersionStatus,
)
from app.models.user import User
from app.services import dropship_subscription_service
from app.services.storefront_section_registry import (
    SECTION_REGISTRY,
    TEMPLATE_PRESETS,
    PageType,
    SectionInstance,
    build_default_pdp_sections,
    sanitize_rich_text_html,
    validate_media_ref,
    validate_page_sections,
    validate_style_tokens,
)

_SAFE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SAFE_PATH_RE = re.compile(r"^/(?:[a-z0-9-]+(?:/[a-z0-9-]+)*)?$")

# Legacy section type -> Section Library v1 mapping
_LEGACY_SECTION_MAP: dict[str, tuple[str, str, dict[str, Any]]] = {
    "hero": ("hero", "split", {}),
    "trust_badges": ("trust_strip", "default", {}),
    "featured_products": ("product_grid", "grid", {"source": "featured", "limit": 8}),
    "categories": ("category_strip", "strip", {}),
    "all_products": ("product_grid", "grid", {"source": "all", "limit": 12}),
    "promo_banner": ("promo_banner", "default", {}),
    "reviews": ("real_reviews", "grid", {"limit": 6}),
}


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class StoreTemplateRead(BaseModel):
    key: str
    name_bn: str
    name_en: str
    description_bn: str
    description_en: str
    preview_image_url: str | None = None
    tier: str
    is_multi_page: bool
    is_active: bool
    sort_order: int
    locked: bool = False


class StorePageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_key: str = Field(min_length=1, max_length=64)
    page_type: PageType
    path: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=160)
    enabled: bool = True
    sort_order: int = 0
    seo_config: dict[str, Any] = Field(default_factory=dict)
    sections: list[SectionInstance] = Field(default_factory=list)


class StorePageRead(BaseModel):
    id: uuid.UUID
    page_key: str
    page_type: str
    path: str
    title: str
    enabled: bool
    sort_order: int
    seo_config: dict[str, Any] = Field(default_factory=dict)
    sections: list[dict[str, Any]] = Field(default_factory=list)


class StoreVersionSummaryRead(BaseModel):
    id: uuid.UUID
    status: str
    version_number: int
    template_key: str
    note: str
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class StoreVersionDetailRead(StoreVersionSummaryRead):
    style_tokens: dict[str, Any] = Field(default_factory=dict)
    header_config: dict[str, Any] = Field(default_factory=dict)
    footer_config: dict[str, Any] = Field(default_factory=dict)
    menus_config: dict[str, Any] = Field(default_factory=dict)
    pages: list[StorePageRead] = Field(default_factory=list)


class PublicStorePageRead(BaseModel):
    page_key: str
    page_type: str
    path: str
    title: str
    sort_order: int
    seo_config: dict[str, Any] = Field(default_factory=dict)
    sections: list[dict[str, Any]] = Field(default_factory=list)


class PublicStoreVersionRead(BaseModel):
    version_number: int
    template_key: str
    style_tokens: dict[str, Any] = Field(default_factory=dict)
    header_config: dict[str, Any] = Field(default_factory=dict)
    footer_config: dict[str, Any] = Field(default_factory=dict)
    menus_config: dict[str, Any] = Field(default_factory=dict)
    pages: list[PublicStorePageRead] = Field(default_factory=list)


class DraftSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_key: str | None = Field(default=None, max_length=48)
    style_tokens: dict[str, Any] | None = None
    header_config: dict[str, Any] | None = None
    footer_config: dict[str, Any] | None = None
    menus_config: dict[str, Any] | None = None
    note: str | None = Field(default=None, max_length=240)
    pages: list[StorePageInput] | None = None
    expected_updated_at: datetime | None = None


class PublishDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=240)


class ApplyTemplateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_key: str = Field(min_length=1, max_length=48)


# ---------------------------------------------------------------------------
# Single Entitlement Helper (used by EVERY write & template-list path)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StorefrontEntitlements:
    plan_slug: str
    is_launch_free_mode: bool
    max_custom_pages: int
    allow_multi_page_templates: bool
    max_sections_per_page: int
    max_published_versions: int
    max_templates: int | None = None


async def resolve_storefront_entitlements(
    db: AsyncSession,
    user_id: uuid.UUID,
) -> StorefrontEntitlements:
    eff = await dropship_subscription_service.resolve_effective_plan(db, user_id)
    plan = eff.plan
    is_business = eff.launch_free_active or (plan.slug or "").lower() == "business"
    return StorefrontEntitlements(
        plan_slug=(plan.slug or "starter").lower(),
        is_launch_free_mode=bool(eff.launch_free_active),
        max_custom_pages=max(0, int(plan.max_custom_pages or (10 if is_business else 0))),
        allow_multi_page_templates=bool(plan.allow_multi_page_templates or is_business),
        max_sections_per_page=max(1, int(plan.max_sections_per_page or 12)),
        max_published_versions=max(1, int(plan.max_published_versions or 10)),
        max_templates=None if (eff.launch_free_active or is_business) else plan.max_templates,
    )


def can_use_template(ent: StorefrontEntitlements, template: StoreTemplate) -> bool:
    if ent.is_launch_free_mode:
        return True
    if template.tier == StoreTemplateTier.BUSINESS.value or template.is_multi_page:
        return ent.plan_slug == "business" or ent.allow_multi_page_templates
    if template.tier == StoreTemplateTier.FREE.value:
        return not (ent.max_templates is not None and template.sort_order >= ent.max_templates)
    return False


def assert_can_use_template(ent: StorefrontEntitlements, template: StoreTemplate) -> None:
    if not template.is_active:
        raise UnprocessableError(f"Template '{template.key}' is not active.")
    from app.core.exceptions import PlanLimitError

    if not can_use_template(ent, template):
        if template.tier == StoreTemplateTier.FREE.value and not template.is_multi_page:
            raise PlanLimitError(
                f"Your plan allows {ent.max_templates or 1} storefront template. "
                "Upgrade to Growth (3 templates) or Business (all 5 templates).",
                message_bn=(
                    f"আপনার প্ল্যানে {ent.max_templates or 1}টি স্টোরফ্রন্ট টেমপ্লেট ব্যবহার করা যাবে। "
                    "৩টি টেমপ্লেটের জন্য Growth অথবা সব ৫টির জন্য Business প্ল্যানে আপগ্রেড করুন।"
                ),
                required_plan="growth",
                current_plan=ent.plan_slug,
                limit=ent.max_templates,
            )
        raise PlanLimitError(
            "This storefront template requires the Business plan. Upgrade on the Billing page.",
            message_bn="এই প্রিমিয়াম টেমপ্লেটটি ব্যবহার করতে Business প্ল্যানে আপগ্রেড করুন।",
            required_plan="business",
            current_plan=ent.plan_slug,
            limit=None,
        )
    if template.is_multi_page and not ent.allow_multi_page_templates:
        raise PlanLimitError(
            "Multi-page templates require the Business plan.",
            message_bn="মাল্টি-পেজ টেমপ্লেট ব্যবহার করতে Business প্ল্যানে আপগ্রেড করুন।",
            required_plan="business",
            current_plan=ent.plan_slug,
            limit=None,
        )


def assert_page_limits(ent: StorefrontEntitlements, pages: list[StorePageInput]) -> None:
    from app.core.exceptions import PlanLimitError

    custom_count = sum(1 for p in pages if p.page_type == StorePageType.CUSTOM.value)
    if custom_count > ent.max_custom_pages:
        raise PlanLimitError(
            f"Your plan allows at most {ent.max_custom_pages} custom pages.",
            message_bn=f"আপনার প্ল্যানে সর্বোচ্চ {ent.max_custom_pages}টি কাস্টম পেজ তৈরি করা যাবে।",
            required_plan="business",
            current_plan=ent.plan_slug,
            limit=ent.max_custom_pages,
        )


# ---------------------------------------------------------------------------
# Legacy 1:1 Mapper & Lazy Version Creation (zero data loss, legacy untouched)
# ---------------------------------------------------------------------------


def _safe_media(url: Any) -> str:
    if not url:
        return ""
    raw = str(url).strip()
    try:
        return validate_media_ref(raw)
    except UnprocessableError:
        return ""


def map_legacy_store_to_v1_spec(store: DropshipperStore) -> dict[str, Any]:
    """Deterministically map legacy DropshipperStore JSON columns into a Version 1 payload."""
    tpl_key = (store.template_id or "modern_tech").strip()
    if tpl_key not in TEMPLATE_PRESETS:
        tpl_key = "modern_tech"
    preset = TEMPLATE_PRESETS[tpl_key]

    legacy_theme = store.theme_config if isinstance(store.theme_config, dict) else {}
    merged_tokens = {**preset["style_tokens"], **{k: v for k, v in legacy_theme.items() if v}}
    try:
        tokens = validate_style_tokens(merged_tokens)
    except UnprocessableError:
        tokens = dict(preset["style_tokens"])

    brand = store.brand_config if isinstance(store.brand_config, dict) else {}
    hero = store.hero_config if isinstance(store.hero_config, dict) else {}
    navbar = store.navbar_config if isinstance(store.navbar_config, dict) else {}
    footer = store.footer_config if isinstance(store.footer_config, dict) else {}
    pages_cfg = store.pages_config if isinstance(store.pages_config, dict) else {}
    legacy_sections = store.sections_config if isinstance(store.sections_config, list) else []

    header_config = {
        "shop_name": str(brand.get("shop_name") or store.slug)[:120],
        "tagline": str(brand.get("tagline") or "")[:200],
        "logo_url": _safe_media(brand.get("logo_url")),
        "favicon_url": _safe_media(brand.get("favicon_url")),
        "announcement_enabled": bool(brand.get("announcement_enabled", False)),
        "announcement_text": str(brand.get("announcement_text") or "")[:200],
        "show_search": bool(navbar.get("show_search", True)),
        "show_cart": bool(navbar.get("show_cart", True)),
        "sticky": bool(navbar.get("sticky", True)),
    }
    footer_config = {
        "about_text": str(footer.get("about_text") or brand.get("tagline") or "")[:500],
        "copyright_text": str(footer.get("copyright_text") or "")[:200],
        "show_social": bool(footer.get("show_social", True)),
        "show_whatsapp": bool(footer.get("show_whatsapp", True)),
        "phone": str(brand.get("phone") or "")[:32],
        "whatsapp": str(brand.get("whatsapp") or "")[:32],
        "email": str(brand.get("email") or "")[:120],
        "address": str(brand.get("address") or "")[:300],
        "facebook_url": str(brand.get("facebook_url") or "")[:300],
        "instagram_url": str(brand.get("instagram_url") or "")[:300],
        "youtube_url": str(brand.get("youtube_url") or "")[:300],
    }
    menus_config = {
        "header_links": navbar.get("links") if isinstance(navbar.get("links"), list) else [],
        "footer_links": footer.get("quick_links")
        if isinstance(footer.get("quick_links"), list)
        else [],
    }

    # Build Home sections 1:1 from legacy sections_config (or template preset if empty)
    home_sections: list[dict[str, Any]] = []
    if legacy_sections:
        ordered = sorted(
            [s for s in legacy_sections if isinstance(s, dict)],
            key=lambda s: int(s.get("order", 0)),
        )
        seen_ids: set[str] = set()
        for idx, ls in enumerate(ordered):
            ltype = str(ls.get("type") or "")
            mapped = _LEGACY_SECTION_MAP.get(ltype)
            if mapped is None:
                continue
            sec_type, variant, extra = mapped
            sec_id = re.sub(r"[^a-z0-9_-]+", "_", str(ls.get("id") or f"{sec_type}_{idx}").lower())
            sec_id = sec_id.strip("_-")[:60] or f"sec_{idx}"
            if sec_id in seen_ids:
                sec_id = f"{sec_id}_{idx}"
            seen_ids.add(sec_id)

            sec_settings: dict[str, Any] = dict(extra)
            if ls.get("title"):
                sec_settings["title"] = str(ls["title"])[:160]
            if ls.get("subtitle"):
                sec_settings["subtitle"] = str(ls["subtitle"])[:300]
            if sec_type == "hero":
                sec_settings["title"] = str(hero.get("title") or sec_settings.get("title") or "")[
                    :160
                ]
                sec_settings["subtitle"] = str(
                    hero.get("subtitle") or sec_settings.get("subtitle") or ""
                )[:400]
                sec_settings["cta_text"] = str(hero.get("cta_text") or "এখনই কিনুন")[:60]
                sec_settings["banner_image_url"] = _safe_media(hero.get("banner_image_url"))
                sec_settings["mobile_banner_url"] = _safe_media(hero.get("mobile_banner_url"))
            home_sections.append(
                {
                    "id": sec_id,
                    "type": sec_type,
                    "variant": variant,
                    "enabled": bool(ls.get("enabled", True)),
                    "settings": sec_settings,
                    "blocks": [],
                }
            )
    if not home_sections:
        home_sections = copy.deepcopy(preset["home_sections"])

    pages: list[dict[str, Any]] = [
        {
            "page_key": "home",
            "page_type": StorePageType.HOME.value,
            "path": "/",
            "title": header_config["shop_name"],
            "enabled": True,
            "sort_order": 0,
            "seo_config": {
                "title": store.seo_title or header_config["shop_name"],
                "description": store.seo_description or header_config["tagline"],
            },
            "sections": home_sections,
        },
        {
            "page_key": "products",
            "page_type": StorePageType.PRODUCTS.value,
            "path": "/products",
            "title": "পণ্যসমূহ",
            "enabled": True,
            "sort_order": 1,
            "seo_config": {},
            "sections": build_default_pdp_sections(),
        },
        {
            "page_key": "about",
            "page_type": StorePageType.ABOUT.value,
            "path": "/about",
            "title": "আমাদের সম্পর্কে",
            "enabled": True,
            "sort_order": 2,
            "seo_config": {},
            "sections": [
                {
                    "id": "about_text",
                    "type": "rich_text",
                    "variant": "default",
                    "enabled": True,
                    "settings": {
                        "title": "আমাদের সম্পর্কে",
                        "html": sanitize_rich_text_html(str(pages_cfg.get("about") or "")),
                    },
                    "blocks": [],
                }
            ],
        },
        {
            "page_key": "contact",
            "page_type": StorePageType.CONTACT.value,
            "path": "/contact",
            "title": "যোগাযোগ",
            "enabled": True,
            "sort_order": 3,
            "seo_config": {},
            "sections": [
                {
                    "id": "contact_main",
                    "type": "contact_info",
                    "variant": "with_form",
                    "enabled": True,
                    "settings": {
                        "title": "যোগাযোগ করুন",
                        "phone": footer_config["phone"],
                        "whatsapp": footer_config["whatsapp"],
                        "email": footer_config["email"],
                        "address": footer_config["address"],
                        "show_form": True,
                    },
                    "blocks": [],
                }
            ],
        },
        {
            "page_key": "policies",
            "page_type": StorePageType.POLICY.value,
            "path": "/policies",
            "title": "রিটার্ন ও প্রাইভেসি পলিসি",
            "enabled": True,
            "sort_order": 4,
            "seo_config": {},
            "sections": [
                {
                    "id": "return_policy",
                    "type": "rich_text",
                    "variant": "default",
                    "enabled": True,
                    "settings": {
                        "title": "রিটার্ন পলিসি",
                        "html": sanitize_rich_text_html(str(pages_cfg.get("return_policy") or "")),
                    },
                    "blocks": [],
                },
                {
                    "id": "privacy_policy",
                    "type": "rich_text",
                    "variant": "default",
                    "enabled": True,
                    "settings": {
                        "title": "প্রাইভেসি পলিসি",
                        "html": sanitize_rich_text_html(str(pages_cfg.get("privacy_policy") or "")),
                    },
                    "blocks": [],
                },
            ],
        },
        {
            "page_key": "faqs",
            "page_type": StorePageType.POLICY.value,
            "path": "/faqs",
            "title": "সাধারণ প্রশ্নোত্তর",
            "enabled": True,
            "sort_order": 5,
            "seo_config": {},
            "sections": [
                {
                    "id": "faqs_main",
                    "type": "faq",
                    "variant": "default",
                    "enabled": True,
                    "settings": {"title": "সাধারণ প্রশ্নোত্তর (FAQ)"},
                    "blocks": [
                        {
                            "id": "faq-b1",
                            "question": "ডেলিভারি কত দিনে পাওয়া যাবে?",
                            "answer": (
                                "ঢাকার ভিতরে ১-২ দিন এবং ঢাকার বাইরে ২-৪ কর্মদিবসের মধ্যে "
                                "ক্যাশ অন ডেলিভারি করা হয়।"
                            ),
                        },
                        {
                            "id": "faq-b2",
                            "question": "অগ্রিম টাকা দিতে হবে কি?",
                            "answer": "না, পণ্য হাতে পেয়ে চেক করে টাকা পরিশোধ করতে পারবেন।",
                        },
                    ],
                }
            ],
        },
    ]

    return {
        "template_key": tpl_key,
        "style_tokens": tokens,
        "header_config": header_config,
        "footer_config": footer_config,
        "menus_config": menus_config,
        "pages": pages,
    }


async def ensure_store_has_version(
    db: AsyncSession,
    store: DropshipperStore,
    *,
    actor_id: uuid.UUID | None = None,
) -> StoreVersion:
    """Idempotently create Version 1 from legacy store columns if no versions exist yet."""
    existing = await db.scalar(
        select(StoreVersion)
        .where(StoreVersion.store_id == store.id)
        .order_by(StoreVersion.version_number.desc())
        .limit(1)
    )
    if existing is not None:
        return existing

    v1_spec = map_legacy_store_to_v1_spec(store)
    is_pub = bool(store.is_published)
    version = StoreVersion(
        store_id=store.id,
        status=StoreVersionStatus.PUBLISHED.value if is_pub else StoreVersionStatus.DRAFT.value,
        version_number=1,
        template_key=v1_spec["template_key"],
        style_tokens=v1_spec["style_tokens"],
        header_config=v1_spec["header_config"],
        footer_config=v1_spec["footer_config"],
        menus_config=v1_spec["menus_config"],
        note="Migrated from legacy storefront settings",
        created_by=actor_id,
        published_at=store.published_at or (datetime.now(UTC) if is_pub else None),
    )
    db.add(version)
    await db.flush()

    for p in v1_spec["pages"]:
        db.add(
            StorePage(
                version_id=version.id,
                page_key=p["page_key"],
                page_type=p["page_type"],
                path=p["path"],
                title=p["title"],
                enabled=p["enabled"],
                sort_order=p["sort_order"],
                seo_config=p["seo_config"],
                sections=p["sections"],
            )
        )

    if is_pub:
        store.published_version_id = version.id
    else:
        store.draft_version_id = version.id
    await db.flush()
    return version


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


async def _get_partner_store(db: AsyncSession, user: User) -> DropshipperStore:
    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    if store is None:
        raise NotFoundError("Storefront not found for this partner.")
    return store


async def _load_version_detail(db: AsyncSession, version: StoreVersion) -> StoreVersionDetailRead:
    await db.refresh(version)
    pages = (
        await db.scalars(
            select(StorePage)
            .where(StorePage.version_id == version.id)
            .order_by(StorePage.sort_order.asc(), StorePage.page_key.asc())
        )
    ).all()
    return StoreVersionDetailRead(
        id=version.id,
        status=version.status,
        version_number=version.version_number,
        template_key=version.template_key,
        note=version.note,
        published_at=version.published_at,
        created_at=version.created_at,
        updated_at=version.updated_at,
        style_tokens=version.style_tokens or {},
        header_config=version.header_config or {},
        footer_config=version.footer_config or {},
        menus_config=version.menus_config or {},
        pages=[
            StorePageRead(
                id=p.id,
                page_key=p.page_key,
                page_type=p.page_type,
                path=p.path,
                title=p.title,
                enabled=p.enabled,
                sort_order=p.sort_order,
                seo_config=p.seo_config or {},
                sections=p.sections or [],
            )
            for p in pages
        ],
    )


async def _next_version_number(db: AsyncSession, store_id: uuid.UUID) -> int:
    max_num = await db.scalar(
        select(func.max(StoreVersion.version_number)).where(StoreVersion.store_id == store_id)
    )
    return int(max_num or 0) + 1


async def _clone_version_as_draft(
    db: AsyncSession,
    store: DropshipperStore,
    source: StoreVersion,
    *,
    actor_id: uuid.UUID,
    note: str = "",
) -> StoreVersion:
    # Enforce max 1 draft per store: replace existing draft if any
    existing_drafts = (
        await db.scalars(
            select(StoreVersion).where(
                StoreVersion.store_id == store.id,
                StoreVersion.status == StoreVersionStatus.DRAFT.value,
            )
        )
    ).all()
    for d in existing_drafts:
        if store.draft_version_id == d.id:
            store.draft_version_id = None
        await db.delete(d)
    await db.flush()

    next_num = await _next_version_number(db, store.id)
    draft = StoreVersion(
        store_id=store.id,
        status=StoreVersionStatus.DRAFT.value,
        version_number=next_num,
        template_key=source.template_key,
        style_tokens=copy.deepcopy(source.style_tokens or {}),
        header_config=copy.deepcopy(source.header_config or {}),
        footer_config=copy.deepcopy(source.footer_config or {}),
        menus_config=copy.deepcopy(source.menus_config or {}),
        note=note[:240],
        created_by=actor_id,
    )
    db.add(draft)
    await db.flush()

    src_pages = (
        await db.scalars(
            select(StorePage)
            .where(StorePage.version_id == source.id)
            .order_by(StorePage.sort_order.asc())
        )
    ).all()
    for p in src_pages:
        db.add(
            StorePage(
                version_id=draft.id,
                page_key=p.page_key,
                page_type=p.page_type,
                path=p.path,
                title=p.title,
                enabled=p.enabled,
                sort_order=p.sort_order,
                seo_config=copy.deepcopy(p.seo_config or {}),
                sections=copy.deepcopy(p.sections or []),
            )
        )
    store.draft_version_id = draft.id
    await db.flush()
    return draft


async def _ensure_faqs_page(db: AsyncSession, version: StoreVersion) -> None:
    existing = await db.scalar(
        select(StorePage.id).where(
            StorePage.version_id == version.id,
            StorePage.page_key == "faqs",
        )
    )
    if existing is not None:
        return
    db.add(
        StorePage(
            version_id=version.id,
            page_key="faqs",
            page_type=StorePageType.POLICY.value,
            path="/faqs",
            title="সাধারণ প্রশ্নোত্তর",
            enabled=True,
            sort_order=5,
            seo_config={},
            sections=[
                {
                    "id": "faqs_main",
                    "type": "faq",
                    "variant": "default",
                    "enabled": True,
                    "settings": {"title": "সাধারণ প্রশ্নোত্তর (FAQ)"},
                    "blocks": [
                        {
                            "id": "faq-b1",
                            "question": "ডেলিভারি কত দিনে পাওয়া যাবে?",
                            "answer": (
                                "ঢাকার ভিতরে ১-২ দিন এবং ঢাকার বাইরে ২-৪ কর্মদিবসের মধ্যে "
                                "ক্যাশ অন ডেলিভারি করা হয়।"
                            ),
                        },
                        {
                            "id": "faq-b2",
                            "question": "অগ্রিম টাকা দিতে হবে কি?",
                            "answer": "না, পণ্য হাতে পেয়ে চেক করে টাকা পরিশোধ করতে পারবেন।",
                        },
                    ],
                }
            ],
        )
    )
    await db.flush()


async def _get_or_create_draft(
    db: AsyncSession,
    store: DropshipperStore,
    actor_id: uuid.UUID,
) -> StoreVersion:
    if store.draft_version_id is not None:
        draft = await db.get(StoreVersion, store.draft_version_id)
        if draft is not None and draft.status == StoreVersionStatus.DRAFT.value:
            await _ensure_faqs_page(db, draft)
            return draft

    draft = await db.scalar(
        select(StoreVersion).where(
            StoreVersion.store_id == store.id,
            StoreVersion.status == StoreVersionStatus.DRAFT.value,
        )
    )
    if draft is not None:
        store.draft_version_id = draft.id
        await db.flush()
        await _ensure_faqs_page(db, draft)
        return draft

    base = await ensure_store_has_version(db, store, actor_id=actor_id)
    if base.status == StoreVersionStatus.DRAFT.value:
        store.draft_version_id = base.id
        await db.flush()
        await _ensure_faqs_page(db, base)
        return base

    cloned = await _clone_version_as_draft(db, store, base, actor_id=actor_id)
    await _ensure_faqs_page(db, cloned)
    return cloned


async def _ensure_default_templates_seeded(db: AsyncSession) -> list[StoreTemplate]:
    rows = list(
        (
            await db.scalars(
                select(StoreTemplate)
                .where(StoreTemplate.is_active.is_(True))
                .order_by(StoreTemplate.sort_order.asc(), StoreTemplate.key.asc())
            )
        ).all()
    )
    existing_keys = {r.key for r in rows}
    defaults = [
        StoreTemplate(
            key="modern_tech",
            name_bn="মডার্ন টেক",
            name_en="Modern Tech",
            description_bn="গ্যাজেট ও ইলেকট্রনিক্সের জন্য পরিচ্ছন্ন আধুনিক স্টোর।",
            description_en="Clean modern storefront tailored for gadgets & electronics.",
            tier=StoreTemplateTier.FREE.value,
            is_multi_page=False,
            is_active=True,
            sort_order=0,
        ),
        StoreTemplate(
            key="minimal_boutique",
            name_bn="মিনিমাল বুটিক",
            name_en="Minimal Boutique",
            description_bn="লাইফস্টাইল ও এলিগ্যান্ট প্রোডাক্টের জন্য মিনিমাল লেআউট।",
            description_en="Minimal editorial layout for lifestyle & boutique catalogs.",
            tier=StoreTemplateTier.FREE.value,
            is_multi_page=False,
            is_active=True,
            sort_order=1,
        ),
        StoreTemplate(
            key="flash_deal",
            name_bn="ফ্ল্যাশ ডিল",
            name_en="Flash Deal",
            description_bn="অফার ও দ্রুত কনভার্সনের জন্য হাই-ইমপ্যাক্ট ডিল স্টোর।",
            description_en="High-conversion deal-focused layout for promotional campaigns.",
            tier=StoreTemplateTier.FREE.value,
            is_multi_page=False,
            is_active=True,
            sort_order=2,
        ),
        StoreTemplate(
            key="mega_store",
            name_bn="মেগা স্টোর",
            name_en="Mega Store",
            description_bn="মার্কেটপ্লেস স্টাইল, মেগা ক্যাটাগরি গ্রিড ও মাল্টি-পেজ ফিল্টার (Business)।",
            description_en="Marketplace-grade multi-page catalog with category grids (Business).",
            tier=StoreTemplateTier.BUSINESS.value,
            is_multi_page=True,
            is_active=True,
            sort_order=3,
        ),
        StoreTemplate(
            key="brand_showcase",
            name_bn="ব্র্যান্ড শোকেস",
            name_en="Brand Showcase",
            description_bn="এডিটোরিয়াল ব্র্যান্ড স্টোরি, বড় ভিজ্যুয়াল ও মাল্টি-পেজ লেআউট (Business)।",
            description_en="Editorial brand story & high-impact multi-page showcase (Business).",
            tier=StoreTemplateTier.BUSINESS.value,
            is_multi_page=True,
            is_active=True,
            sort_order=4,
        ),
    ]
    missing = [d for d in defaults if d.key not in existing_keys]
    if missing:
        db.add_all(missing)
        await db.flush()
        rows = list(
            (
                await db.scalars(
                    select(StoreTemplate)
                    .where(StoreTemplate.is_active.is_(True))
                    .order_by(StoreTemplate.sort_order.asc(), StoreTemplate.key.asc())
                )
            ).all()
        )
    return rows


# ---------------------------------------------------------------------------
# Partner Builder API Service Methods
# ---------------------------------------------------------------------------


async def list_templates(db: AsyncSession, user: User) -> list[StoreTemplateRead]:
    ent = await resolve_storefront_entitlements(db, user.id)
    templates = await _ensure_default_templates_seeded(db)
    return [
        StoreTemplateRead(
            key=t.key,
            name_bn=t.name_bn,
            name_en=t.name_en,
            description_bn=t.description_bn,
            description_en=t.description_en,
            preview_image_url=t.preview_image_url,
            tier=t.tier,
            is_multi_page=t.is_multi_page,
            is_active=t.is_active,
            sort_order=t.sort_order,
            locked=not can_use_template(ent, t),
        )
        for t in templates
    ]


async def get_draft(db: AsyncSession, user: User) -> StoreVersionDetailRead:
    store = await _get_partner_store(db, user)
    draft = await _get_or_create_draft(db, store, user.id)
    await db.commit()
    return await _load_version_detail(db, draft)


async def save_draft(
    db: AsyncSession,
    user: User,
    payload: DraftSaveRequest,
) -> StoreVersionDetailRead:
    store = await _get_partner_store(db, user)
    ent = await resolve_storefront_entitlements(db, user.id)
    draft = await _get_or_create_draft(db, store, user.id)

    if payload.expected_updated_at is not None and draft.updated_at is not None:
        exp_ts = payload.expected_updated_at
        cur_ts = draft.updated_at
        if exp_ts.tzinfo is None:
            exp_ts = exp_ts.replace(tzinfo=UTC)
        if cur_ts.tzinfo is None:
            cur_ts = cur_ts.replace(tzinfo=UTC)
        if abs((cur_ts - exp_ts).total_seconds()) > 1.0:
            raise ConflictError(
                "Draft was updated in another session. Please reload to avoid overwriting changes."
            )

    if payload.template_key is not None and payload.template_key != draft.template_key:
        await _ensure_default_templates_seeded(db)
        tpl = await db.get(StoreTemplate, payload.template_key)
        if tpl is None:
            raise NotFoundError(f"Template '{payload.template_key}' not found.")
        assert_can_use_template(ent, tpl)
        draft.template_key = tpl.key

    if payload.style_tokens is not None:
        draft.style_tokens = validate_style_tokens(payload.style_tokens)
    if payload.header_config is not None:
        draft.header_config = payload.header_config
    if payload.footer_config is not None:
        draft.footer_config = payload.footer_config
    if payload.menus_config is not None:
        draft.menus_config = payload.menus_config
    if payload.note is not None:
        draft.note = payload.note.strip()[:240]

    if payload.pages is not None:
        assert_page_limits(ent, payload.pages)
        seen_keys: set[str] = set()
        seen_paths: set[str] = set()
        validated_pages: list[tuple[StorePageInput, list[dict[str, Any]]]] = []
        for p in payload.pages:
            if not _SAFE_KEY_RE.match(p.page_key):
                raise UnprocessableError(f"Invalid page_key '{p.page_key}'.")
            if not _SAFE_PATH_RE.match(p.path):
                raise UnprocessableError(f"Invalid page path '{p.path}'.")
            if p.page_key in seen_keys or p.path in seen_paths:
                raise UnprocessableError("Duplicate page_key or path in version.")
            seen_keys.add(p.page_key)
            seen_paths.add(p.path)
            clean_sections = validate_page_sections(
                list(p.sections),
                page_type=p.page_type,
                max_sections=ent.max_sections_per_page,
            )
            validated_pages.append((p, clean_sections))

        existing_pages = (
            await db.scalars(select(StorePage).where(StorePage.version_id == draft.id))
        ).all()
        old_title_by_key = {ep.page_key: (ep.title or "").strip() for ep in existing_pages}

        await db.execute(delete(StorePage).where(StorePage.version_id == draft.id))
        await db.flush()
        for idx, (p, clean_sections) in enumerate(validated_pages):
            new_title = p.title.strip()[:160]
            old_title = old_title_by_key.get(p.page_key, "")
            if old_title and new_title and new_title != old_title:
                for sec in clean_sections:
                    if sec.get("type") == "rich_text" and isinstance(sec.get("settings"), dict):
                        sec_title = str(sec["settings"].get("title") or "").strip()
                        if not sec_title or sec_title == old_title:
                            sec["settings"]["title"] = new_title[:160]
                        break
            db.add(
                StorePage(
                    version_id=draft.id,
                    page_key=p.page_key,
                    page_type=p.page_type,
                    path=p.path,
                    title=new_title,
                    enabled=bool(p.enabled),
                    sort_order=p.sort_order if p.sort_order else idx,
                    seo_config=p.seo_config,
                    sections=clean_sections,
                )
            )

    await db.commit()
    return await _load_version_detail(db, draft)


async def publish_draft(
    db: AsyncSession,
    user: User,
    note: str = "",
) -> StoreVersionDetailRead:
    store = await _get_partner_store(db, user)
    ent = await resolve_storefront_entitlements(db, user.id)
    draft = await _get_or_create_draft(db, store, user.id)

    await _ensure_default_templates_seeded(db)
    tpl = await db.get(StoreTemplate, draft.template_key)
    if tpl is not None:
        assert_can_use_template(ent, tpl)

    # Archive any currently published version(s) before publishing the new immutable version
    prev_published = (
        await db.scalars(
            select(StoreVersion)
            .where(
                StoreVersion.store_id == store.id,
                StoreVersion.status == StoreVersionStatus.PUBLISHED.value,
            )
            .order_by(StoreVersion.version_number.desc())
        )
    ).all()
    for pv in prev_published:
        pv.status = StoreVersionStatus.ARCHIVED.value

    now = datetime.now(UTC)
    draft.status = StoreVersionStatus.PUBLISHED.value
    draft.published_at = now
    if note.strip():
        draft.note = note.strip()[:240]

    # Sync logo_url between draft header_config/header section and store.brand_config
    brand_dict = dict(store.brand_config or {})
    hdr_dict = dict(draft.header_config or {})
    draft_pages_for_logo = (
        await db.scalars(select(StorePage).where(StorePage.version_id == draft.id))
    ).all()
    section_logo = ""
    for pg in draft_pages_for_logo:
        for sec in pg.sections or []:
            if isinstance(sec, dict) and sec.get("type") == "header" and sec.get("enabled", True):
                candidate = str((sec.get("settings") or {}).get("logo_url") or "").strip()
                if candidate:
                    section_logo = candidate
                    break
        if section_logo:
            break
    effective_logo = (
        section_logo
        or str(brand_dict.get("logo_url") or "").strip()
        or str(hdr_dict.get("logo_url") or "").strip()
    )
    if effective_logo:
        brand_dict["logo_url"] = effective_logo
        hdr_dict["logo_url"] = effective_logo
        store.brand_config = brand_dict
        draft.header_config = hdr_dict

    was_published = bool(store.is_published)
    store.published_version_id = draft.id
    store.draft_version_id = None
    store.is_published = True
    if not was_published or store.published_at is None:
        store.published_at = now
    await db.flush()

    # Prune oldest archived versions beyond plan retention limit (keep last N published/archived)
    history = (
        await db.scalars(
            select(StoreVersion)
            .where(
                StoreVersion.store_id == store.id,
                StoreVersion.status.in_(
                    [StoreVersionStatus.PUBLISHED.value, StoreVersionStatus.ARCHIVED.value]
                ),
            )
            .order_by(StoreVersion.version_number.desc())
        )
    ).all()
    if len(history) > ent.max_published_versions:
        for stale in history[ent.max_published_versions :]:
            if stale.id != store.published_version_id:
                await db.delete(stale)

    from app.services import storefront_revalidation

    storefront_revalidation.mark_store_changed(db, store_id=store.id, slug=store.slug)
    await db.commit()
    return await _load_version_detail(db, draft)


async def list_versions(db: AsyncSession, user: User) -> list[StoreVersionSummaryRead]:
    store = await _get_partner_store(db, user)
    rows = (
        await db.scalars(
            select(StoreVersion)
            .where(StoreVersion.store_id == store.id)
            .order_by(StoreVersion.version_number.desc())
        )
    ).all()
    return [
        StoreVersionSummaryRead(
            id=v.id,
            status=v.status,
            version_number=v.version_number,
            template_key=v.template_key,
            note=v.note,
            published_at=v.published_at,
            created_at=v.created_at,
            updated_at=v.updated_at,
        )
        for v in rows
    ]


async def restore_version_as_draft(
    db: AsyncSession,
    user: User,
    version_id: uuid.UUID,
) -> StoreVersionDetailRead:
    store = await _get_partner_store(db, user)
    ent = await resolve_storefront_entitlements(db, user.id)
    target = await db.scalar(
        select(StoreVersion).where(
            StoreVersion.id == version_id,
            StoreVersion.store_id == store.id,
        )
    )
    if target is None:
        raise NotFoundError("Store version not found.")

    await _ensure_default_templates_seeded(db)
    tpl = await db.get(StoreTemplate, target.template_key)
    if tpl is not None:
        assert_can_use_template(ent, tpl)

    draft = await _clone_version_as_draft(
        db,
        store,
        target,
        actor_id=user.id,
        note=f"Restored from v{target.version_number}",
    )
    await db.commit()
    return await _load_version_detail(db, draft)


async def discard_draft(db: AsyncSession, user: User) -> dict[str, bool]:
    store = await _get_partner_store(db, user)
    drafts = (
        await db.scalars(
            select(StoreVersion).where(
                StoreVersion.store_id == store.id,
                StoreVersion.status == StoreVersionStatus.DRAFT.value,
            )
        )
    ).all()
    discarded = False
    for d in drafts:
        if store.draft_version_id == d.id:
            store.draft_version_id = None
        await db.delete(d)
        discarded = True
    store.draft_version_id = None
    await db.commit()
    return {"discarded": discarded}


async def apply_template(
    db: AsyncSession,
    user: User,
    template_key: str,
) -> StoreVersionDetailRead:
    """Apply a template preset to the partner's draft, preserving matching section content."""
    store = await _get_partner_store(db, user)
    ent = await resolve_storefront_entitlements(db, user.id)
    await _ensure_default_templates_seeded(db)

    tpl = await db.get(StoreTemplate, template_key)
    if tpl is None:
        raise NotFoundError(f"Template '{template_key}' not found.")
    assert_can_use_template(ent, tpl)

    draft = await _get_or_create_draft(db, store, user.id)
    preset = TEMPLATE_PRESETS.get(tpl.key, TEMPLATE_PRESETS["modern_tech"])

    draft.template_key = tpl.key
    draft.style_tokens = copy.deepcopy(preset["style_tokens"])

    # Preserve content/settings for home sections whose types match the new preset
    home_page = await db.scalar(
        select(StorePage).where(
            StorePage.version_id == draft.id,
            StorePage.page_key == "home",
        )
    )
    if home_page is not None:
        existing_by_type: dict[str, list[dict[str, Any]]] = {}
        for sec in home_page.sections or []:
            if isinstance(sec, dict) and sec.get("type"):
                existing_by_type.setdefault(str(sec["type"]), []).append(sec)

        merged_home: list[dict[str, Any]] = []
        for preset_sec in copy.deepcopy(preset["home_sections"]):
            stype = str(preset_sec["type"])
            matches = existing_by_type.get(stype)
            if matches:
                prev = matches.pop(0)
                raw_prev_settings = prev.get("settings")
                prev_settings: dict[str, Any] = (
                    raw_prev_settings if isinstance(raw_prev_settings, dict) else {}
                )
                # Keep non-empty partner content while adopting the new template's variant
                merged_settings = {
                    **preset_sec.get("settings", {}),
                    **{k: v for k, v in prev_settings.items() if v not in ("", None)},
                }
                preset_sec["settings"] = merged_settings
                if isinstance(prev.get("blocks"), list) and prev["blocks"]:
                    preset_sec["blocks"] = copy.deepcopy(prev["blocks"])
            merged_home.append(preset_sec)
        home_page.sections = merged_home

    await db.commit()
    return await _load_version_detail(db, draft)


# ---------------------------------------------------------------------------
# Public Storefront Resolution (with seamless legacy fallback)
# ---------------------------------------------------------------------------


async def get_public_published_version(
    db: AsyncSession,
    store: DropshipperStore,
) -> PublicStoreVersionRead | None:
    """Resolve the store's published version; return None to fall back to legacy columns."""
    if store.published_version_id is None:
        return None
    version = await db.get(StoreVersion, store.published_version_id)
    if version is None or version.status != StoreVersionStatus.PUBLISHED.value:
        return None
    pages = (
        await db.scalars(
            select(StorePage)
            .where(
                StorePage.version_id == version.id,
                StorePage.enabled.is_(True),
            )
            .order_by(StorePage.sort_order.asc(), StorePage.page_key.asc())
        )
    ).all()
    plan_feats = await dropship_subscription_service.get_cached_store_plan_features(
        db, store.id, store.dropshipper_id
    )
    now_utc = datetime.now(UTC)
    grace_end = store.premium_grace_ends_at
    if grace_end is not None and grace_end.tzinfo is None:
        grace_end = grace_end.replace(tzinfo=UTC)
    in_grace = bool(grace_end is not None and now_utc < grace_end)
    allow_custom = bool(
        plan_feats.allow_multi_page_templates
        or plan_feats.max_custom_pages > 0
        or plan_feats.launch_free_active
        or plan_feats.plan_slug == "business"
        or in_grace
    )
    visible_pages = [p for p in pages if allow_custom or p.page_type != StorePageType.CUSTOM.value]
    return PublicStoreVersionRead(
        version_number=version.version_number,
        template_key=version.template_key,
        style_tokens=version.style_tokens or {},
        header_config=version.header_config or {},
        footer_config=version.footer_config or {},
        menus_config=version.menus_config or {},
        pages=[
            PublicStorePageRead(
                page_key=p.page_key,
                page_type=p.page_type,
                path=p.path,
                title=p.title,
                sort_order=p.sort_order,
                seo_config=p.seo_config or {},
                sections=[
                    s for s in (p.sections or []) if isinstance(s, dict) and s.get("enabled", True)
                ],
            )
            for p in visible_pages
        ],
    )


def get_section_registry_metadata() -> list[dict[str, Any]]:
    """Export typed section registry metadata for partner UI / schema parity."""
    return [
        {
            "type": spec.type,
            "label_bn": spec.label_bn,
            "label_en": spec.label_en,
            "variants": list(spec.variants),
            "allowed_pages": list(spec.allowed_pages),
            "max_blocks": spec.max_blocks,
            "fields": [
                {
                    "name": f.name,
                    "kind": f.kind,
                    "max_length": f.max_length,
                    "options": list(f.options),
                    "default": f.default,
                }
                for f in spec.fields
            ],
        }
        for spec in SECTION_REGISTRY.values()
    ]


# ---------------------------------------------------------------------------
# Signed Expiring Draft Preview Token (Phase 7 — noindex, no-store)
# ---------------------------------------------------------------------------


def _sign_preview_payload(payload_b64: str) -> str:
    import hashlib
    import hmac

    from app.core.config import settings

    secret = settings.secret_key.encode("utf-8")
    return hmac.new(secret, f"sf-preview:{payload_b64}".encode(), hashlib.sha256).hexdigest()


async def create_draft_preview_token(
    db: AsyncSession,
    user: User,
    *,
    ttl_minutes: int = 30,
) -> dict[str, Any]:
    import base64
    import json
    from datetime import timedelta

    store = await _get_partner_store(db, user)
    draft = await _get_or_create_draft(db, store, user.id)
    await db.commit()

    expires_at = datetime.now(UTC) + timedelta(minutes=max(5, min(ttl_minutes, 120)))
    raw = json.dumps(
        {
            "slug": store.slug,
            "store_id": str(store.id),
            "version_id": str(draft.id),
            "exp": int(expires_at.timestamp()),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign_preview_payload(payload_b64)
    token = f"{payload_b64}.{sig}"
    return {
        "token": token,
        "slug": store.slug,
        "preview_path": f"/preview/store/{store.slug}?token={token}",
        "expires_at": expires_at.isoformat(),
    }


async def verify_and_resolve_draft_preview_version(
    db: AsyncSession,
    slug: str,
    token: str,
) -> tuple[DropshipperStore, PublicStoreVersionRead]:
    import base64
    import hmac
    import json

    parts = token.strip().split(".")
    if len(parts) != 2:
        raise PermissionDeniedError("Invalid preview token.", code="invalid_preview_token")
    payload_b64, sig = parts
    expected = _sign_preview_payload(payload_b64)
    if not hmac.compare_digest(sig, expected):
        raise PermissionDeniedError("Invalid preview token.", code="invalid_preview_token")

    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise PermissionDeniedError("Invalid preview token.", code="invalid_preview_token") from exc

    if int(data.get("exp", 0)) < int(datetime.now(UTC).timestamp()):
        raise PermissionDeniedError("Preview link has expired.", code="preview_token_expired")
    if str(data.get("slug", "")).lower() != slug.strip().lower():
        raise PermissionDeniedError(
            "Preview token does not match store.", code="invalid_preview_token"
        )

    store = await db.get(DropshipperStore, uuid.UUID(str(data["store_id"])))
    if store is None:
        raise NotFoundError("Store not found.")
    version = await db.get(StoreVersion, uuid.UUID(str(data["version_id"])))
    if version is None or version.store_id != store.id:
        raise NotFoundError("Draft version not found.")

    pages = (
        await db.scalars(
            select(StorePage)
            .where(StorePage.version_id == version.id)
            .order_by(StorePage.sort_order.asc(), StorePage.page_key.asc())
        )
    ).all()
    pub_ver = PublicStoreVersionRead(
        version_number=version.version_number,
        template_key=version.template_key,
        style_tokens=version.style_tokens or {},
        header_config=version.header_config or {},
        footer_config=version.footer_config or {},
        menus_config=version.menus_config or {},
        pages=[
            PublicStorePageRead(
                page_key=p.page_key,
                page_type=p.page_type,
                path=p.path,
                title=p.title,
                sort_order=p.sort_order,
                seo_config=p.seo_config or {},
                sections=[
                    s for s in (p.sections or []) if isinstance(s, dict) and s.get("enabled", True)
                ],
            )
            for p in pages
            if p.enabled
        ],
    )
    return store, pub_ver


async def resolve_owner_draft_preview_version(
    db: AsyncSession,
    store: DropshipperStore,
    user_id: uuid.UUID,
) -> PublicStoreVersionRead:
    """Build the owner's current draft version payload for authenticated private Live Preview."""
    draft = await _get_or_create_draft(db, store, user_id)
    pages = (
        await db.scalars(
            select(StorePage)
            .where(StorePage.version_id == draft.id)
            .order_by(StorePage.sort_order.asc(), StorePage.page_key.asc())
        )
    ).all()
    return PublicStoreVersionRead(
        version_number=draft.version_number,
        template_key=draft.template_key,
        style_tokens=draft.style_tokens or {},
        header_config=draft.header_config or {},
        footer_config=draft.footer_config or {},
        menus_config=draft.menus_config or {},
        pages=[
            PublicStorePageRead(
                page_key=p.page_key,
                page_type=p.page_type,
                path=p.path,
                title=p.title,
                sort_order=p.sort_order,
                seo_config=p.seo_config or {},
                sections=[
                    s for s in (p.sections or []) if isinstance(s, dict) and s.get("enabled", True)
                ],
            )
            for p in pages
        ],
    )


class ResetTemplateDefaultsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool = False
    template_key: str | None = Field(default=None, max_length=64)


async def reset_draft_to_template_defaults(
    db: AsyncSession,
    user: User,
    payload: ResetTemplateDefaultsRequest,
) -> StoreVersionDetailRead:
    """Deterministically reset draft style tokens & home sections to template defaults.

    Requires explicit confirm=True. Preserves store brand, logo, and products.
    """
    if not payload.confirm:
        raise UnprocessableError("Resetting to template defaults requires confirm=true.")

    store = await _get_partner_store(db, user)
    draft = await _get_or_create_draft(db, store, actor_id=user.id)
    target_key = (payload.template_key or draft.template_key or "modern_tech").strip()
    preset = TEMPLATE_PRESETS.get(target_key)
    if preset is None:
        raise NotFoundError(f"Template '{target_key}' not found.")

    ent = await resolve_storefront_entitlements(db, user.id)
    await _ensure_default_templates_seeded(db)
    tmpl = await db.scalar(select(StoreTemplate).where(StoreTemplate.key == target_key))
    if tmpl is None:
        raise NotFoundError(f"Template '{target_key}' not found.")
    assert_can_use_template(ent, tmpl)

    draft.template_key = target_key
    draft.style_tokens = copy.deepcopy(preset["style_tokens"])
    home = await db.scalar(
        select(StorePage).where(StorePage.version_id == draft.id, StorePage.page_key == "home")
    )
    if home is not None:
        home.sections = copy.deepcopy(preset["home_sections"])[: ent.max_sections_per_page]
    await db.commit()
    await db.refresh(draft)
    return await _load_version_detail(db, draft)


def get_template_demo_preview(template_key: str) -> dict[str, Any]:
    """Return deterministic Bangla demo storefront data for template gallery previews."""
    preset = TEMPLATE_PRESETS.get(template_key.strip())
    if preset is None:
        raise NotFoundError(f"Template '{template_key}' not found.")
    return {
        "template_key": template_key.strip(),
        "style_tokens": copy.deepcopy(preset["style_tokens"]),
        "home_sections": copy.deepcopy(preset["home_sections"]),
        "demo_products": [
            {
                "slug": "demo-earbuds-pro",
                "title": "ওয়্যারলেস ইয়ারবাডস প্রো (ANC)",
                "selling_price": 1490,
                "compare_at_price": 1990,
                "is_verified": True,
                "verified_label": "যাচাইকৃত পণ্য",
                "warranty_summary": "6 মাসের রিপ্লেসমেন্ট ওয়ারেন্টি",
                "in_stock": True,
            },
            {
                "slug": "demo-smart-watch",
                "title": "অ্যামোলেড স্মার্ট ওয়াচ সিরিজ ৯",
                "selling_price": 2250,
                "compare_at_price": 2800,
                "is_verified": True,
                "verified_label": "যাচাইকৃত পণ্য",
                "warranty_summary": "6 মাসের রিপ্লেসমেন্ট ওয়ারেন্টি",
                "in_stock": True,
            },
            {
                "slug": "demo-powerbank-20k",
                "title": "২০,০০০mAh ফাস্ট চার্জিং পাওয়ার ব্যাংক",
                "selling_price": 1650,
                "compare_at_price": 2100,
                "is_verified": False,
                "verified_label": "",
                "warranty_summary": "3 মাসের সার্ভিস ওয়ারেন্টি",
                "in_stock": True,
            },
            {
                "slug": "demo-neckband-ultra",
                "title": "ম্যাগনেটিক ব্লুটুথ নেকব্যান্ড আল্ট্রা",
                "selling_price": 890,
                "compare_at_price": 1250,
                "is_verified": True,
                "verified_label": "যাচাইকৃত পণ্য",
                "warranty_summary": "",
                "in_stock": True,
            },
        ],
    }
