from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import WriteModel
from app.schemas.site_footer import clean, no_html

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

RESERVED_CMS_SLUGS = frozenset(
    {
        "admin",
        "api",
        "about-us",
        "blogs",
        "cart",
        "checkout",
        "contact-us",
        "dashboard",
        "dropshipper",
        "dropshipping",
        "faqs",
        "forgot-password",
        "login",
        "media",
        "order-status",
        "p",
        "preview",
        "privacy-policy",
        "products",
        "register",
        "reset-password",
        "s",
        "search",
        "shipping-returns",
        "store-moved",
        "sustainability",
        "verify-email",
    }
)


def _safe_href(value: str) -> str:
    v = value.strip()
    if not v:
        return ""
    low = v.lower()
    if low.startswith(("javascript:", "data:", "vbscript:", "//")):
        raise ValueError("Unsafe URL scheme")
    if not (v.startswith("/") or low.startswith(("http://", "https://", "mailto:", "tel:"))):
        raise ValueError("Link must start with /, http(s)://, mailto: or tel:")
    return v


def _safe_color(value: str, fallback: str) -> str:
    v = value.strip()
    if not v:
        return fallback
    if _HEX_RE.match(v):
        return v.lower()
    raise ValueError("Color must be a 6-digit hex code like #0b5e56")


class SectionStyleConfig(BaseModel):
    background: str = Field("", max_length=24)
    text_color: str = Field("", max_length=24)
    padding: Literal["compact", "normal", "spacious"] = "normal"
    text_align: Literal["left", "center", "right"] = "left"
    font_scale: Literal["sm", "base", "lg"] = "base"

    @field_validator("background", "text_color")
    @classmethod
    def _val_color(cls, v: str) -> str:
        s = v.strip()
        if not s:
            return ""
        if not _HEX_RE.match(s):
            raise ValueError("Use a 6-digit hex color like #ffffff")
        return s.lower()


class HomeSectionContent(BaseModel):
    heading: str = Field("", max_length=160)
    heading_bn: str = Field("", max_length=160)
    body: str = Field("", max_length=4000)
    body_bn: str = Field("", max_length=4000)
    cta_label: str = Field("", max_length=80)
    cta_label_bn: str = Field("", max_length=80)
    cta_href: str = Field("", max_length=255)
    image_url: str = Field("", max_length=255)
    badge: str = Field("", max_length=80)
    badge_bn: str = Field("", max_length=80)

    _clean = field_validator(
        "heading",
        "heading_bn",
        "body",
        "body_bn",
        "cta_label",
        "cta_label_bn",
        "cta_href",
        "image_url",
        "badge",
        "badge_bn",
        mode="before",
    )(clean)
    _plain = field_validator(
        "heading",
        "heading_bn",
        "cta_label",
        "cta_label_bn",
        "badge",
        "badge_bn",
    )(no_html)

    @field_validator("cta_href")
    @classmethod
    def _val_href(cls, v: str) -> str:
        return _safe_href(v)


class HomeLayoutSection(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    key: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=120)
    label_bn: str = Field("", max_length=120)
    enabled: bool = True
    is_custom: bool = False
    custom_type: Literal["", "rich_text", "promo_banner", "cta_strip", "feature_grid"] = ""
    custom_content: HomeSectionContent = Field(default_factory=HomeSectionContent)
    style: SectionStyleConfig = Field(default_factory=SectionStyleConfig)


class HomeLayoutWrite(WriteModel):
    sections: list[HomeLayoutSection] = Field(min_length=1, max_length=40)
    note: str = Field("", max_length=240)


class CmsRevisionSummary(BaseModel):
    id: UUID
    target_key: str
    version_number: int
    status: str
    note: str
    created_by_id: UUID | None = None
    created_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)


class HomeLayoutAdminResponse(BaseModel):
    published: list[HomeLayoutSection]
    draft: list[HomeLayoutSection] | None = None
    has_draft: bool = False
    revisions: list[CmsRevisionSummary] = Field(default_factory=list)


class HomeLayoutPublicResponse(BaseModel):
    sections: list[HomeLayoutSection]
    is_default: bool = False


class CustomPageSection(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    type: Literal["hero", "rich_text", "cta_banner", "feature_grid", "faq_list"] = "rich_text"
    enabled: bool = True
    title: str = Field("", max_length=160)
    title_bn: str = Field("", max_length=160)
    body: str = Field("", max_length=6000)
    body_bn: str = Field("", max_length=6000)
    cta_label: str = Field("", max_length=80)
    cta_label_bn: str = Field("", max_length=80)
    cta_href: str = Field("", max_length=255)
    image_url: str = Field("", max_length=255)
    style: SectionStyleConfig = Field(default_factory=SectionStyleConfig)

    @field_validator("cta_href")
    @classmethod
    def _val_href(cls, v: str) -> str:
        return _safe_href(v)


class CustomPageCreate(WriteModel):
    slug: str = Field(min_length=2, max_length=100)
    title: str = Field(min_length=1, max_length=160)
    title_bn: str = Field("", max_length=160)
    seo_title: str = Field("", max_length=160)
    seo_description: str = Field("", max_length=320)
    og_image_url: str = Field("", max_length=255)
    sections: list[CustomPageSection] = Field(default_factory=list, max_length=30)

    _clean = field_validator(
        "slug",
        "title",
        "title_bn",
        "seo_title",
        "seo_description",
        "og_image_url",
        mode="before",
    )(clean)
    _plain = field_validator("title", "title_bn", "seo_title", "seo_description")(no_html)

    @field_validator("slug")
    @classmethod
    def _val_slug(cls, v: str) -> str:
        s = v.strip().lower()
        if not _SLUG_RE.match(s):
            raise ValueError("Slug must contain only lowercase letters, numbers, and hyphens")
        if s in RESERVED_CMS_SLUGS:
            raise ValueError(f"Slug '{s}' is reserved by the storefront")
        return s


class CustomPageWrite(WriteModel):
    slug: str | None = Field(None, min_length=2, max_length=100)
    title: str = Field(min_length=1, max_length=160)
    title_bn: str = Field("", max_length=160)
    seo_title: str = Field("", max_length=160)
    seo_description: str = Field("", max_length=320)
    og_image_url: str = Field("", max_length=255)
    sections: list[CustomPageSection] = Field(default_factory=list, max_length=30)
    note: str = Field("", max_length=240)

    _clean = field_validator(
        "title",
        "title_bn",
        "seo_title",
        "seo_description",
        "og_image_url",
        "note",
        mode="before",
    )(clean)
    _plain = field_validator("title", "title_bn", "seo_title", "seo_description")(no_html)

    @field_validator("slug")
    @classmethod
    def _val_slug(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip().lower()
        if not _SLUG_RE.match(s):
            raise ValueError("Slug must contain only lowercase letters, numbers, and hyphens")
        if s in RESERVED_CMS_SLUGS:
            raise ValueError(f"Slug '{s}' is reserved by the storefront")
        return s


class CustomPageSummary(BaseModel):
    id: UUID
    slug: str
    title: str
    title_bn: str
    status: str
    has_draft: bool = False
    seo_title: str
    seo_description: str
    section_count: int = 0
    published_at: datetime | None = None
    updated_at: datetime


class CustomPageDetail(BaseModel):
    id: UUID
    slug: str
    title: str
    title_bn: str
    status: str
    seo_title: str
    seo_description: str
    og_image_url: str
    sections: list[CustomPageSection]
    draft_payload: dict[str, Any] | None = None
    has_draft: bool = False
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    revisions: list[CmsRevisionSummary] = Field(default_factory=list)


class CustomPagePublic(BaseModel):
    slug: str
    title: str
    title_bn: str
    seo_title: str
    seo_description: str
    og_image_url: str
    sections: list[CustomPageSection]
    published_at: datetime | None = None


class DraftEnvelopeResponse(BaseModel):
    target_key: str
    has_draft: bool = False
    draft: dict[str, Any] | None = None
    revisions: list[CmsRevisionSummary] = Field(default_factory=list)


class PublishNoteRequest(WriteModel):
    note: str = Field("", max_length=240)
