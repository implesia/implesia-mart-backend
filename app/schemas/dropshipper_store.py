"""Pydantic schemas & strict XSS/hex validators for multi-tenant dropshipper storefronts."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.dropshipper_store import StoreTemplateId
from app.schemas.dropshipper_subscription import PublicStorePlanFeatures
from app.schemas.order import OrderTracking
from app.schemas.product import clean_line, clean_media_ref

RESERVED_STORE_SLUGS: frozenset[str] = frozenset(
    {
        "admin",
        "api",
        "assets",
        "about-us",
        "blogs",
        "cart",
        "checkout",
        "contact-us",
        "dashboard",
        "dropshipper",
        "dropshipping",
        "faqs",
        "health",
        "implesia",
        "login",
        "media",
        "metrics",
        "order-status",
        "preview",
        "privacy-policy",
        "products",
        "register",
        "s",
        "search",
        "seller",
        "shipping-returns",
        "static",
        "store",
        "stores",
        "sustainability",
        "www",
    }
)

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,78}[a-z0-9])?$")
_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_META_PIXEL_RE = re.compile(r"^\d{10,20}$")
_GTM_RE = re.compile(r"^GTM-[A-Z0-9]{4,16}$")
_GA4_RE = re.compile(r"^G-[A-Z0-9]{6,16}$")
_TIKTOK_RE = re.compile(r"^[A-Z0-9]{8,32}$")
_SITE_VERIFICATION_RE = re.compile(r"^[A-Za-z0-9._-]{8,120}$")
_TEST_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

StoreSectionType = Literal[
    "hero",
    "trust_badges",
    "featured_products",
    "categories",
    "all_products",
    "promo_banner",
    "reviews",
]


def _validate_hex(value: str) -> str:
    cleaned = value.strip()
    if not _HEX_RE.fullmatch(cleaned):
        raise ValueError("Color must be a valid 6-digit hex code like #4F46E5")
    return cleaned


def _validate_optional_pattern(
    value: str | None, pattern: re.Pattern[str], label: str
) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if "<" in cleaned or ">" in cleaned or not pattern.fullmatch(cleaned):
        raise ValueError(f"Invalid {label} format")
    return cleaned


class StoreThemeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary_color: str = "#4F46E5"
    secondary_color: str = "#0F172A"
    accent_color: str = "#10B981"
    button_color: str = "#4F46E5"
    button_text_color: str = "#FFFFFF"
    header_bg: str = "#FFFFFF"
    background_color: str = "#F8FAFC"

    @field_validator(
        "primary_color",
        "secondary_color",
        "accent_color",
        "button_color",
        "button_text_color",
        "header_bg",
        "background_color",
    )
    @classmethod
    def _check_hex(cls, value: str) -> str:
        return _validate_hex(value)


_MAX_STORE_JSON_BYTES = 65_536


def is_safe_store_href(raw: str) -> bool:
    """Allowlist for partner-authored links: #..., /..., https://..., tel:..., mailto:..."""
    val = (raw or "").strip()
    if not val:
        return False
    low = val.lower()
    if low.startswith(("javascript:", "data:", "vbscript:", "http://")):
        return False
    return low.startswith(("#", "/", "https://", "tel:", "mailto:"))


def validate_social_url(raw: str) -> str:
    """Strict social URL validator: reject non-URLs (e.g. javascript:alert(1))."""
    from urllib.parse import urlparse

    val = clean_line(raw or "", 300)
    if not val:
        return ""
    low = val.lower()
    if low.startswith(("javascript:", "data:", "vbscript:")):
        raise ValueError("Unsafe URL scheme is not allowed")
    parsed = urlparse(val)
    if parsed.scheme not in ("https", "http") or not parsed.netloc or " " in val:
        raise ValueError("Social URL must start with https:// and be a valid URL")
    return val


def sanitize_brand_dict_for_read(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Read-time sanitizer for legacy brand_config rows (never mutates DB)."""
    data = dict(raw or {})
    for key in ("facebook_url", "instagram_url", "youtube_url"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            try:
                data[key] = validate_social_url(val)
            except ValueError:
                data[key] = ""
    return data


def sanitize_hero_dict_for_read(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Read-time sanitizer for legacy hero_config rows (never mutates DB)."""
    data = dict(raw or {})
    cta_href = data.get("cta_href")
    if isinstance(cta_href, str) and cta_href.strip() and not is_safe_store_href(cta_href):
        data["cta_href"] = "#products"
    return data


def _check_json_size(data: dict[str, Any], field_name: str) -> None:
    import json

    encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if len(encoded) > _MAX_STORE_JSON_BYTES:
        raise ValueError(f"{field_name} exceeds maximum allowed size of 64 KB")


class StoreNavChildLinkConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str = Field(min_length=1, max_length=60)
    label_bn: str = Field(default="", max_length=60)
    label_en: str = Field(default="", max_length=60)
    href: str = Field(min_length=1, max_length=200)

    @field_validator("label")
    @classmethod
    def _clean_label(cls, value: str) -> str:
        cleaned = clean_line(value, 60)
        if not cleaned:
            raise ValueError("Link label cannot be empty")
        return cleaned

    @field_validator("label_bn", "label_en")
    @classmethod
    def _clean_optional_label(cls, value: str) -> str:
        return clean_line(value or "", 60)

    @field_validator("href")
    @classmethod
    def _clean_href(cls, value: str) -> str:
        cleaned = clean_line(value, 200)
        if not is_safe_store_href(cleaned):
            raise ValueError(
                "Link href must start with #, /, https://, tel:, or mailto: "
                "(javascript:, data:, vbscript: are not allowed)"
            )
        return cleaned


class StoreNavLinkConfig(StoreNavChildLinkConfig):
    children: list[StoreNavChildLinkConfig] = Field(default_factory=list, max_length=8)


class StoreNavbarConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    links: list[StoreNavLinkConfig] = Field(default_factory=list, max_length=10)
    show_search: bool = True
    show_cart: bool = True
    sticky: bool = True


class StoreFooterConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    about_text: str = Field(default="", max_length=5000)
    quick_links: list[StoreNavLinkConfig] = Field(default_factory=list, max_length=10)
    show_social: bool = True
    show_whatsapp: bool = True
    copyright_text: str = Field(default="", max_length=200)


class StorePagesConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    about: str = Field(default="", max_length=5000)
    faq: str = Field(default="", max_length=5000)
    return_policy: str = Field(default="", max_length=5000)
    privacy_policy: str = Field(default="", max_length=5000)


def _sanitize_nav_leaf(item: dict[str, Any]) -> dict[str, Any] | None:
    href = str(item.get("href") or "").strip()
    label = clean_line(str(item.get("label") or ""), 60)
    label_bn = clean_line(str(item.get("label_bn") or ""), 60)
    label_en = clean_line(str(item.get("label_en") or ""), 60)
    effective_label = label or label_en or label_bn
    if not effective_label or not is_safe_store_href(href):
        return None
    out: dict[str, Any] = {"label": effective_label, "href": href[:200]}
    if label_bn:
        out["label_bn"] = label_bn
    if label_en:
        out["label_en"] = label_en
    return out


def _sanitize_nav_link_item(item: dict[str, Any]) -> dict[str, Any] | None:
    out = _sanitize_nav_leaf(item)
    if out is None:
        return None
    raw_children = item.get("children")
    if isinstance(raw_children, list) and raw_children:
        clean_children: list[dict[str, Any]] = []
        for child in raw_children[:8]:
            if isinstance(child, dict):
                cleaned = _sanitize_nav_leaf(child)
                if cleaned is not None:
                    clean_children.append(cleaned)
        if clean_children:
            out["children"] = clean_children
    return out


def sanitize_navbar_config_for_read(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None or not isinstance(raw, dict):
        return raw
    out = dict(raw)
    links = out.get("links")
    if isinstance(links, list):
        safe_links = []
        for item in links[:10]:
            if not isinstance(item, dict):
                continue
            cleaned = _sanitize_nav_link_item(item)
            if cleaned:
                safe_links.append(cleaned)
        out["links"] = safe_links
    return out


def sanitize_footer_config_for_read(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None or not isinstance(raw, dict):
        return raw
    out = dict(raw)
    links = out.get("quick_links")
    if isinstance(links, list):
        safe_links = []
        for item in links[:10]:
            if not isinstance(item, dict):
                continue
            cleaned = _sanitize_nav_link_item(item)
            if cleaned:
                safe_links.append(cleaned)
        out["quick_links"] = safe_links
    if isinstance(out.get("about_text"), str):
        out["about_text"] = out["about_text"][:5000]
    return out


def sanitize_pages_config_for_read(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None or not isinstance(raw, dict):
        return raw
    out = dict(raw)
    for key in ("about", "faq", "return_policy", "privacy_policy"):
        if isinstance(out.get(key), str):
            out[key] = out[key][:5000]
    return out


class StoreBrandConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_name: str = Field(default="", max_length=160)
    tagline: str = Field(default="", max_length=200)
    logo_url: str | None = Field(default=None, max_length=500)
    favicon_url: str | None = Field(default=None, max_length=500)
    phone: str = Field(default="", max_length=32)
    whatsapp: str = Field(default="", max_length=32)
    email: str = Field(default="", max_length=160)
    address: str = Field(default="", max_length=400)
    facebook_url: str = Field(default="", max_length=300)
    instagram_url: str = Field(default="", max_length=300)
    youtube_url: str = Field(default="", max_length=300)
    announcement_text: str = Field(default="", max_length=200)
    announcement_enabled: bool = False

    @field_validator(
        "shop_name",
        "tagline",
        "phone",
        "whatsapp",
        "email",
        "address",
        "announcement_text",
    )
    @classmethod
    def _clean_text(cls, value: str) -> str:
        return clean_line(value, 400)

    @field_validator("facebook_url", "instagram_url", "youtube_url")
    @classmethod
    def _clean_social(cls, value: str) -> str:
        return validate_social_url(value)

    @field_validator("logo_url", "favicon_url")
    @classmethod
    def _clean_media(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return clean_media_ref(value)


class StoreHeroConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=160)
    subtitle: str = Field(default="", max_length=320)
    cta_text: str = Field(default="Shop Now", max_length=40)
    cta_href: str = Field(default="#products", max_length=200)
    banner_image_url: str | None = Field(default=None, max_length=500)
    mobile_banner_url: str | None = Field(default=None, max_length=500)

    @field_validator("title", "subtitle", "cta_text")
    @classmethod
    def _clean_hero(cls, value: str) -> str:
        return clean_line(value, 320)

    @field_validator("cta_href")
    @classmethod
    def _clean_cta_href(cls, value: str) -> str:
        cleaned = clean_line(value, 200)
        if not cleaned:
            return "#products"
        if not is_safe_store_href(cleaned):
            raise ValueError(
                "Hero CTA href must start with #, /, https://, tel:, or mailto: "
                "(javascript:, data:, vbscript: are not allowed)"
            )
        return cleaned

    @field_validator("banner_image_url", "mobile_banner_url")
    @classmethod
    def _clean_hero_media(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return clean_media_ref(value)


class StoreSectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=48)
    type: StoreSectionType
    enabled: bool = True
    title: str = Field(default="", max_length=120)
    subtitle: str = Field(default="", max_length=240)
    order: int = Field(default=0, ge=0, le=100)


StorePublishBlockerCode = Literal[
    "partner_not_approved",
    "partner_suspended",
    "plan_hold",
    "no_products",
    "shop_name_missing",
    "shop_phone_missing",
]


class StorePublishBlocker(BaseModel):
    code: StorePublishBlockerCode
    message: str
    message_bn: str


class StorePublishReadiness(BaseModel):
    can_publish: bool
    is_published: bool
    published_at: datetime | None = None
    partner_status: str
    active_products_count: int
    blockers: list[StorePublishBlocker] = Field(default_factory=list)


class AdminStoreDiagnosticRead(BaseModel):
    """Read-only diagnostic explaining why a storefront slug is or is not publicly visible."""

    query_slug: str | None = None
    matched_by: Literal["store_slug", "slug_redirect", "profile_shop_slug", "profile_id", "none"]
    store_exists: bool
    store_slug: str | None = None
    redirect_from_slug: str | None = None
    is_published: bool
    published_at: datetime | None = None
    profile_exists: bool
    profile_id: uuid.UUID | None = None
    profile_status: str | None = None
    profile_shop_name: str | None = None
    profile_shop_slug: str | None = None
    slug_mismatch: bool = False
    active_products_count: int = 0
    public_visible: bool = False
    failing_conditions: list[str] = Field(default_factory=list)
    public_url: str | None = None


class DropshipperStoreRead(BaseModel):
    """Owner-facing store configuration. Masks meta_capi_token via has_meta_capi_token."""

    id: uuid.UUID
    dropshipper_id: uuid.UUID
    profile_id: uuid.UUID
    slug: str
    is_published: bool
    published_at: datetime | None = None
    publish_readiness: StorePublishReadiness | None = None
    template_id: StoreTemplateId
    default_language: Literal["bn", "en"] = "bn"
    theme_config: StoreThemeConfig
    brand_config: StoreBrandConfig
    hero_config: StoreHeroConfig
    sections_config: list[StoreSectionConfig]
    navbar_config: dict[str, Any] | None = None
    footer_config: dict[str, Any] | None = None
    pages_config: dict[str, Any] | None = None
    seo_title: str
    seo_description: str
    seo_og_image_url: str | None
    google_site_verification: str | None
    bing_site_verification: str | None
    meta_pixel_id: str | None
    has_meta_capi_token: bool
    meta_test_event_code: str | None
    gtm_id: str | None
    ga4_measurement_id: str | None
    tiktok_pixel_id: str | None
    plan_features: PublicStorePlanFeatures = Field(default_factory=PublicStorePlanFeatures)
    created_at: datetime
    updated_at: datetime


class DropshipperStoreUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str | None = Field(default=None, min_length=3, max_length=80)
    is_published: bool | None = None
    template_id: StoreTemplateId | None = None
    default_language: Literal["bn", "en"] | None = None
    theme_config: StoreThemeConfig | None = None
    brand_config: StoreBrandConfig | None = None
    hero_config: StoreHeroConfig | None = None
    sections_config: list[StoreSectionConfig] | None = Field(default=None, max_length=20)
    navbar_config: StoreNavbarConfig | None = None
    footer_config: StoreFooterConfig | None = None
    pages_config: StorePagesConfig | None = None

    @field_validator("navbar_config", "footer_config", "pages_config", mode="before")
    @classmethod
    def _check_config_size(cls, value: Any, info: Any) -> Any:
        if isinstance(value, dict):
            _check_json_size(value, str(info.field_name or "config"))
        return value

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if cleaned in RESERVED_STORE_SLUGS:
            raise ValueError(f"Slug '{cleaned}' is reserved and cannot be used")
        if not _SLUG_RE.fullmatch(cleaned):
            raise ValueError(
                "Slug must be 3-80 lowercase letters, numbers, or hyphens "
                "(no leading/trailing hyphen)"
            )
        return cleaned


class DropshipperStoreSeoTrackingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seo_title: str | None = Field(default=None, max_length=120)
    seo_description: str | None = Field(default=None, max_length=320)
    seo_og_image_url: str | None = Field(default=None, max_length=500)
    google_site_verification: str | None = Field(default=None, max_length=120)
    bing_site_verification: str | None = Field(default=None, max_length=120)
    meta_pixel_id: str | None = Field(default=None, max_length=32)
    meta_capi_token: str | None = Field(default=None, max_length=512)
    meta_test_event_code: str | None = Field(default=None, max_length=64)
    gtm_id: str | None = Field(default=None, max_length=32)
    ga4_measurement_id: str | None = Field(default=None, max_length=32)
    tiktok_pixel_id: str | None = Field(default=None, max_length=40)

    @field_validator("seo_title", "seo_description")
    @classmethod
    def _clean_seo(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return clean_line(value, 320)

    @field_validator("seo_og_image_url")
    @classmethod
    def _clean_og(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return clean_media_ref(value)

    @field_validator("google_site_verification")
    @classmethod
    def _check_google(cls, value: str | None) -> str | None:
        return _validate_optional_pattern(value, _SITE_VERIFICATION_RE, "Google site verification")

    @field_validator("bing_site_verification")
    @classmethod
    def _check_bing(cls, value: str | None) -> str | None:
        return _validate_optional_pattern(value, _SITE_VERIFICATION_RE, "Bing site verification")

    @field_validator("meta_pixel_id")
    @classmethod
    def _check_meta_pixel(cls, value: str | None) -> str | None:
        return _validate_optional_pattern(value, _META_PIXEL_RE, "Meta Pixel ID")

    @field_validator("meta_test_event_code")
    @classmethod
    def _check_test_code(cls, value: str | None) -> str | None:
        return _validate_optional_pattern(value, _TEST_CODE_RE, "Meta Test Event Code")

    @field_validator("gtm_id")
    @classmethod
    def _check_gtm(cls, value: str | None) -> str | None:
        return _validate_optional_pattern(value, _GTM_RE, "Google Tag Manager ID")

    @field_validator("ga4_measurement_id")
    @classmethod
    def _check_ga4(cls, value: str | None) -> str | None:
        return _validate_optional_pattern(value, _GA4_RE, "GA4 Measurement ID")

    @field_validator("tiktok_pixel_id")
    @classmethod
    def _check_tiktok(cls, value: str | None) -> str | None:
        return _validate_optional_pattern(value, _TIKTOK_RE, "TikTok Pixel ID")

    @field_validator("meta_capi_token")
    @classmethod
    def _check_capi_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return ""
        if "<" in cleaned or ">" in cleaned or any(ch.isspace() for ch in cleaned):
            raise ValueError("Invalid Meta CAPI access token")
        return cleaned


class DropshipperStoreMediaUploadResponse(BaseModel):
    url: str
    field: Literal["hero_banner", "mobile_banner", "logo", "favicon", "og_image"]


class DropshipperStoreProductImportItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: uuid.UUID
    custom_title: str | None = Field(default=None, max_length=200)
    selling_price: int = Field(ge=1, le=10_000_000)
    compare_at_price: int | None = Field(default=None, ge=0, le=10_000_000)
    is_featured: bool = False
    is_active: bool = True
    sort_order: int = Field(default=0, ge=0, le=100_000)

    @model_validator(mode="after")
    def _validate_compare_at_price(self) -> DropshipperStoreProductImportItem:
        if self.compare_at_price is not None and self.compare_at_price < self.selling_price:
            raise ValueError(
                "Compare-at (MRP) price must be greater than or equal to selling price"
            )
        return self


class DropshipperStoreProductImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[DropshipperStoreProductImportItem] = Field(min_length=1, max_length=50)


class DropshipperStoreProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    custom_title: str | None = Field(default=None, max_length=200)
    selling_price: int | None = Field(default=None, ge=1, le=10_000_000)
    compare_at_price: int | None = Field(default=None, ge=0, le=10_000_000)
    is_featured: bool | None = None
    is_active: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=100_000)


class DropshipperStoreProductRead(BaseModel):
    """Owner-facing imported product row (dropship_price included; never cost_price)."""

    id: uuid.UUID
    store_id: uuid.UUID
    product_id: uuid.UUID
    product_slug: str
    title: str
    custom_title: str | None
    image_src: str
    dropship_price: int
    min_sell_price: int | None
    max_sell_price: int | None
    selling_price: int
    compare_at_price: int | None
    estimated_profit: int
    stock_quantity: int | None
    upstream_available: bool
    is_featured: bool
    is_active: bool
    sort_order: int
    created_at: datetime
    updated_at: datetime


class DropshipperStoreProductListResponse(BaseModel):
    items: list[DropshipperStoreProductRead]
    total: int


# ---------------------------------------------------------------------------
# Public Multi-Tenant Storefront Schemas (ZERO SECRET / WHOLESALE LEAKAGE)
# ---------------------------------------------------------------------------


class PublicStorefrontRead(BaseModel):
    """Public storefront payload. NEVER includes meta_capi_token or wholesale prices."""

    slug: str
    template_id: StoreTemplateId
    default_language: Literal["bn", "en"] = "bn"
    theme_config: StoreThemeConfig
    brand_config: StoreBrandConfig
    hero_config: StoreHeroConfig
    sections_config: list[StoreSectionConfig]
    navbar_config: dict[str, Any] | None = None
    footer_config: dict[str, Any] | None = None
    pages_config: dict[str, Any] | None = None
    seo_title: str
    seo_description: str
    seo_og_image_url: str | None
    google_site_verification: str | None
    bing_site_verification: str | None
    meta_pixel_id: str | None
    gtm_id: str | None
    ga4_measurement_id: str | None
    tiktok_pixel_id: str | None
    orders_on_hold: bool = False
    plan_features: PublicStorePlanFeatures = Field(default_factory=PublicStorePlanFeatures)
    published_version: dict[str, Any] | None = None
    primary_custom_domain: str | None = None


class PublicStoreVariantRead(BaseModel):
    id: uuid.UUID
    options: dict[str, str]
    label: str
    sku: str
    selling_price: int
    stock_quantity: int | None
    weight_grams: int | None
    is_active: bool


class PublicStoreMediaItem(BaseModel):
    kind: Literal["image", "video", "youtube"]
    url: str
    youtube_id: str = ""
    thumbnail: str = ""
    alt: str = ""


class PublicStoreProductRead(BaseModel):
    """Public storefront product. NEVER exposes dropship_price, cost_price, or supplier_id."""

    id: uuid.UUID
    product_id: uuid.UUID
    source_type: Literal["implesia", "external"] = "implesia"
    slug: str
    title: str
    subtitle: str
    description: str
    category_slug: str
    category_name: str
    selling_price: int
    compare_at_price: int | None
    stock_quantity: int | None
    in_stock: bool
    weight_grams: int | None
    has_variants: bool
    is_featured: bool
    image_src: str
    media: list[PublicStoreMediaItem]
    variants: list[PublicStoreVariantRead]
    highlights: list[str] = Field(default_factory=list)
    specs: list[dict[str, str]] = Field(default_factory=list)
    faqs: list[dict[str, str]] = Field(default_factory=list)
    # Growth-feature slots (Phase 9 verified badge & warranty summary; hidden when null/false)
    is_verified: bool = False
    verified_label: str | None = None
    warranty_summary: str | None = None


class PublicStoreProductListResponse(BaseModel):
    items: list[PublicStoreProductRead]
    total: int
    page: int
    page_size: int
    pages: int


class PublicStoreReviewItem(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    product_slug: str
    product_title: str
    reviewer_name: str
    rating: int
    headline: str
    comment: str
    is_verified_purchase: bool
    created_at: datetime


class PublicStoreReviewListResponse(BaseModel):
    items: list[PublicStoreReviewItem]
    total: int
    average_rating: float = 0.0


class PublicStoreRoutingRead(BaseModel):
    """Lightweight public routing payload for live stores only (F2/S3)."""

    slug: str
    canonical_slug: str
    redirect_slug: str | None = None
    primary_custom_domain: str | None = None


class PublicStoreOrderItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: Literal["implesia", "external"] = "implesia"
    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    quantity: int = Field(ge=1, le=100)


class PublicStoreOrderQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PublicStoreOrderItemInput] = Field(min_length=1, max_length=20)
    district: str = Field(default="", max_length=80)
    area: str = Field(default="", max_length=120)
    delivery_zone: Literal["inside", "suburban", "outside"] | None = None


class PublicStoreOrderQuoteLine(BaseModel):
    product_id: uuid.UUID
    variant_id: uuid.UUID | None
    title: str
    slug: str
    image_src: str
    quantity: int
    unit_price: int
    line_total: int


class PublicStoreOrderQuoteResponse(BaseModel):
    lines: list[PublicStoreOrderQuoteLine]
    delivery_zone: str
    total_weight_grams: int
    subtotal: int
    shipping: int
    total: int


class PublicStoreOrderCreateRequest(PublicStoreOrderQuoteRequest):
    model_config = ConfigDict(extra="forbid")

    customer_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=6, max_length=32)
    address: str = Field(min_length=4, max_length=400)
    note: str = Field(default="", max_length=500)
    tracking: OrderTracking | None = None
    # Widget token for public storefront checkout & landing funnel. Blank is treated
    # as missing. Verified via siteverify when TURNSTILE_SECRET_KEY is set (and
    # fail-closed in production). Not stored.
    turnstile_token: str | None = Field(default=None, max_length=2048)
    # First-touch marketing attribution captured from storefront session (e.g. utm_campaign=kit)
    utm_source: str | None = Field(default=None, max_length=64)
    utm_medium: str | None = Field(default=None, max_length=64)
    utm_campaign: str | None = Field(default=None, max_length=64)
    utm_content: str | None = Field(default=None, max_length=64)

    @field_validator("customer_name", "phone", "district", "area", "address", "note")
    @classmethod
    def _clean_public_order(cls, value: str) -> str:
        return clean_line(value, 500)

    @field_validator("utm_source", "utm_medium", "utm_campaign", "utm_content", mode="before")
    @classmethod
    def _clean_utm_fields(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        text = clean_line(value, 64)
        return text or None

    @field_validator("turnstile_token", mode="before")
    @classmethod
    def _turnstile_token(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        text = value.strip()
        return text or None


class PublicStoreOrderCreateResponse(BaseModel):
    order_number: str
    sub_order_numbers: list[str] = Field(default_factory=list)
    analytics_event_id: str
    status: str
    subtotal: int
    shipping: int
    total: int
    created_at: datetime
