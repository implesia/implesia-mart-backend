"""Section schema registry, style tokens, presets, and server-side validation/sanitization."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings
from app.core.exceptions import UnprocessableError

PageType = Literal["home", "products", "about", "contact", "policy", "custom"]
LinkKind = Literal["page_ref", "product", "category", "https", "tel", "mailto", "whatsapp"]

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_SAFE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SAFE_PATH_RE = re.compile(r"^/(?:[a-z0-9-]+(?:/[a-z0-9-]+)*)?$")
_PHONE_RE = re.compile(r"^\+?[0-9\s\-()]{6,24}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_ALLOWED_HTML_TAGS = frozenset(
    {
        "p",
        "br",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "ul",
        "ol",
        "li",
        "h2",
        "h3",
        "h4",
        "a",
        "blockquote",
    }
)
_VOID_HTML_TAGS = frozenset({"br"})
_DROP_CONTENT_TAGS = frozenset({"script", "style", "iframe", "object", "embed", "svg", "noscript"})
_MAX_RICH_TEXT_LEN = 12_000
_MAX_SHORT_TEXT_LEN = 300
_MAX_LONG_TEXT_LEN = 2_000


class StyleTokens(BaseModel):
    """Storefront design tokens extending the legacy theme_config color variables."""

    model_config = ConfigDict(extra="ignore")

    primary_color: str = "#0b5e56"
    secondary_color: str = "#0f172a"
    accent_color: str = "#f59e0b"
    button_color: str = "#0b5e56"
    button_text_color: str = "#ffffff"
    header_bg: str = "#ffffff"
    background_color: str = "#f8fafc"

    font_heading: Literal["plus_jakarta", "hind_siliguri", "inter", "playfair"] = "hind_siliguri"
    font_body: Literal["hind_siliguri", "inter", "plus_jakarta"] = "hind_siliguri"
    radius: Literal["none", "sm", "md", "lg", "full"] = "md"
    density: Literal["compact", "comfortable", "spacious"] = "comfortable"
    button_style: Literal["solid", "outline", "pill"] = "solid"
    card_style: Literal["bordered", "elevated", "flat"] = "bordered"
    header_style: Literal["classic", "centered", "minimal"] = "classic"


class SectionLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: LinkKind = "page_ref"
    value: str = Field(default="/", max_length=320)
    label: str = Field(default="", max_length=120)


class SectionStyleConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    padding_y: Literal["none", "sm", "md", "lg", "xl"] = "md"
    bg_color: str = Field(default="", max_length=24)
    bg_image_url: str = Field(default="", max_length=500)
    text_color: str = Field(default="", max_length=24)
    heading_size: Literal["sm", "md", "lg", "xl"] = "md"
    heading_weight: Literal["semibold", "bold", "extrabold"] = "bold"
    text_align: Literal["left", "center", "right"] = "left"


class SectionInstance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    type: str = Field(min_length=1, max_length=48)
    variant: str = Field(default="default", max_length=32)
    enabled: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    style: SectionStyleConfig | None = None


@dataclass(frozen=True)
class FieldSpec:
    name: str
    kind: Literal["text", "textarea", "rich_text", "image", "link", "boolean", "number", "select"]
    max_length: int = _MAX_SHORT_TEXT_LEN
    options: tuple[str, ...] = ()
    default: Any = ""


@dataclass(frozen=True)
class SectionSpec:
    type: str
    label_bn: str
    label_en: str
    variants: tuple[str, ...]
    allowed_pages: tuple[PageType, ...]
    max_blocks: int = 12
    fields: tuple[FieldSpec, ...] = ()
    block_fields: tuple[FieldSpec, ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)


ALL_CONTENT_PAGES: tuple[PageType, ...] = (
    "home",
    "products",
    "about",
    "contact",
    "policy",
    "custom",
)
PDP_PAGES: tuple[PageType, ...] = ("products",)

SECTION_REGISTRY: dict[str, SectionSpec] = {
    # --- General / Storefront Pages (14) ---
    "announcement_bar": SectionSpec(
        type="announcement_bar",
        label_bn="অ্যানাউন্সমেন্ট বার",
        label_en="Announcement Bar",
        variants=("default", "accent"),
        allowed_pages=ALL_CONTENT_PAGES,
        max_blocks=3,
        fields=(
            FieldSpec("text", "text", 200, default="সারা বাংলাদেশে ক্যাশ অন ডেলিভারি"),
            FieldSpec("text_en", "text", 200, default=""),
            FieldSpec("bg_color", "text", 20, default=""),
            FieldSpec("text_color", "text", 20, default=""),
            FieldSpec("link", "link", default={"kind": "page_ref", "value": "/"}),
        ),
    ),
    "header": SectionSpec(
        type="header",
        label_bn="হেডার",
        label_en="Header",
        variants=("classic", "centered", "minimal"),
        allowed_pages=ALL_CONTENT_PAGES,
        max_blocks=8,
        fields=(
            FieldSpec("logo_url", "image", 500, default=""),
            FieldSpec("show_search", "boolean", default=True),
            FieldSpec("show_cart", "boolean", default=True),
            FieldSpec("sticky", "boolean", default=True),
        ),
    ),
    "hero": SectionSpec(
        type="hero",
        label_bn="হিরো ব্যানার",
        label_en="Hero Banner",
        variants=("split", "full_bleed", "slider"),
        allowed_pages=("home", "custom"),
        max_blocks=5,
        fields=(
            FieldSpec("title", "text", 160, default=""),
            FieldSpec("subtitle", "textarea", 400, default=""),
            FieldSpec("cta_text", "text", 60, default="এখনই কিনুন"),
            FieldSpec("cta_link", "link", default={"kind": "page_ref", "value": "/products"}),
            FieldSpec("banner_image_url", "image", 500, default=""),
            FieldSpec("mobile_banner_url", "image", 500, default=""),
        ),
        block_fields=(
            FieldSpec("title", "text", 160, default=""),
            FieldSpec("subtitle", "textarea", 300, default=""),
            FieldSpec("image_url", "image", 500, default=""),
            FieldSpec("cta_text", "text", 60, default=""),
            FieldSpec("cta_link", "link", default={"kind": "page_ref", "value": "/products"}),
        ),
    ),
    "trust_strip": SectionSpec(
        type="trust_strip",
        label_bn="ট্রাস্ট স্ট্রিপ",
        label_en="Trust Strip",
        variants=("default", "compact", "cards"),
        allowed_pages=("home", "about", "custom"),
        max_blocks=6,
        fields=(FieldSpec("title", "text", 120, default="কেন আমাদের থেকে কিনবেন"),),
        block_fields=(
            FieldSpec("icon", "text", 40, default="verified"),
            FieldSpec("title", "text", 80, default="ক্যাশ অন ডেলিভারি"),
            FieldSpec("subtitle", "text", 160, default="সারা বাংলাদেশে হোম ডেলিভারি"),
        ),
    ),
    "category_strip": SectionSpec(
        type="category_strip",
        label_bn="ক্যাটাগরি লিস্ট",
        label_en="Category Strip / Grid",
        variants=("strip", "grid"),
        allowed_pages=("home", "products", "custom"),
        max_blocks=12,
        fields=(
            FieldSpec("title", "text", 120, default="ক্যাটাগরি অনুযায়ী দেখুন"),
            FieldSpec("subtitle", "text", 200, default=""),
        ),
    ),
    "product_grid": SectionSpec(
        type="product_grid",
        label_bn="প্রোডাক্ট গ্রিড",
        label_en="Product Grid / Carousel",
        variants=("grid", "carousel"),
        allowed_pages=("home", "products", "custom"),
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 120, default="জনপ্রিয় পণ্যসমূহ"),
            FieldSpec("subtitle", "text", 200, default=""),
            FieldSpec(
                "source",
                "select",
                options=("featured", "best_selling", "new", "by_category", "all"),
                default="featured",
            ),
            FieldSpec("category_slug", "text", 80, default=""),
            FieldSpec("limit", "number", default=8),
        ),
    ),
    "promo_banner": SectionSpec(
        type="promo_banner",
        label_bn="প্রোমো ব্যানার",
        label_en="Promo Banner",
        variants=("default", "split", "countdown"),
        allowed_pages=("home", "products", "custom"),
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 160, default="বিশেষ অফার চলছে"),
            FieldSpec("subtitle", "textarea", 300, default=""),
            FieldSpec("image_url", "image", 500, default=""),
            FieldSpec("cta_text", "text", 60, default="অফার দেখুন"),
            FieldSpec("cta_link", "link", default={"kind": "page_ref", "value": "/products"}),
        ),
    ),
    "image_with_text": SectionSpec(
        type="image_with_text",
        label_bn="ছবি ও টেক্সট",
        label_en="Image With Text",
        variants=("image_left", "image_right"),
        allowed_pages=("home", "about", "custom"),
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 160, default=""),
            FieldSpec("body", "rich_text", _MAX_RICH_TEXT_LEN, default=""),
            FieldSpec("image_url", "image", 500, default=""),
            FieldSpec("cta_text", "text", 60, default=""),
            FieldSpec("cta_link", "link", default={"kind": "page_ref", "value": "/products"}),
        ),
    ),
    "real_reviews": SectionSpec(
        type="real_reviews",
        label_bn="কাস্টমার রিভিউ",
        label_en="Verified Customer Reviews",
        variants=("grid", "carousel"),
        allowed_pages=("home", "about", "custom"),
        max_blocks=12,
        fields=(
            FieldSpec("title", "text", 120, default="কাস্টমারদের মতামত"),
            FieldSpec("subtitle", "text", 200, default=""),
            FieldSpec("limit", "number", default=6),
        ),
        block_fields=(
            FieldSpec("reviewer_name", "text", 80, default=""),
            FieldSpec("rating", "number", default=5),
            FieldSpec("comment", "textarea", 600, default=""),
            FieldSpec("image_url", "image", 500, default=""),
        ),
    ),
    "faq": SectionSpec(
        type="faq",
        label_bn="সাধারণ প্রশ্নোত্তর",
        label_en="FAQ Accordion",
        variants=("default", "two_column"),
        allowed_pages=("home", "about", "contact", "policy", "custom"),
        max_blocks=20,
        fields=(FieldSpec("title", "text", 120, default="সাধারণ প্রশ্নোত্তর"),),
        block_fields=(
            FieldSpec("question", "text", 200, default=""),
            FieldSpec("answer", "textarea", 1000, default=""),
        ),
    ),
    "rich_text": SectionSpec(
        type="rich_text",
        label_bn="রিচ টেক্সট",
        label_en="Rich Text",
        variants=("default", "narrow"),
        allowed_pages=ALL_CONTENT_PAGES,
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 160, default=""),
            FieldSpec("html", "rich_text", _MAX_RICH_TEXT_LEN, default=""),
        ),
    ),
    "contact_info": SectionSpec(
        type="contact_info",
        label_bn="যোগাযোগের তথ্য ও ফর্ম",
        label_en="Contact Info & Form",
        variants=("default", "with_form"),
        allowed_pages=("contact", "about", "custom"),
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 120, default="আমাদের সাথে যোগাযোগ করুন"),
            FieldSpec("phone", "text", 32, default=""),
            FieldSpec("whatsapp", "text", 32, default=""),
            FieldSpec("email", "text", 120, default=""),
            FieldSpec("address", "textarea", 300, default=""),
            FieldSpec("show_form", "boolean", default=True),
        ),
    ),
    "newsletter_whatsapp": SectionSpec(
        type="newsletter_whatsapp",
        label_bn="হোয়াটসঅ্যাপ / আপডেট সি-টি-এ",
        label_en="Newsletter / WhatsApp CTA",
        variants=("whatsapp", "newsletter"),
        allowed_pages=("home", "about", "contact", "custom"),
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 160, default="অফার জানতে হোয়াটসঅ্যাপে যুক্ত হোন"),
            FieldSpec("subtitle", "text", 240, default=""),
            FieldSpec("cta_text", "text", 60, default="হোয়াটসঅ্যাপে মেসেজ দিন"),
            FieldSpec("cta_link", "link", default={"kind": "whatsapp", "value": ""}),
        ),
    ),
    "newsletter_capture": SectionSpec(
        type="newsletter_capture",
        label_bn="নিউজলেটার / লিড ক্যাপচার",
        label_en="Newsletter / Lead Capture",
        variants=("card", "inline", "banner"),
        allowed_pages=ALL_CONTENT_PAGES,
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 160, default="বিশেষ অফার ও ডিসকাউন্ট পান"),
            FieldSpec(
                "subtitle",
                "textarea",
                300,
                default="নতুন পণ্য ও এক্সক্লুসিভ ডিসকাউন্টের খবর সবার আগে পেতে সাবস্ক্রাইব করুন।",
            ),
            FieldSpec("button_text", "text", 60, default="সাবস্ক্রাইব করুন"),
            FieldSpec("placeholder_email", "text", 120, default="আপনার ইমেইল লিখুন"),
            FieldSpec("placeholder_phone", "text", 120, default="মোবাইল নম্বর (ঐচ্ছিক)"),
            FieldSpec("collect_name", "boolean", default=False),
            FieldSpec("collect_phone", "boolean", default=True),
            FieldSpec("success_message", "text", 200, default="ধন্যবাদ! আপনি সফলভাবে সাবস্ক্রাইব করেছেন।"),
        ),
    ),
    "footer": SectionSpec(
        type="footer",
        label_bn="ফুটার",
        label_en="Footer",
        variants=("default", "minimal"),
        allowed_pages=ALL_CONTENT_PAGES,
        max_blocks=10,
        fields=(
            FieldSpec("about_text", "textarea", 500, default=""),
            FieldSpec("copyright_text", "text", 200, default=""),
            FieldSpec("show_social", "boolean", default=True),
            FieldSpec("show_whatsapp", "boolean", default=True),
        ),
    ),
    # --- Product Detail Page (PDP) Sections (9) ---
    "pdp_gallery": SectionSpec(
        type="pdp_gallery",
        label_bn="প্রোডাক্ট গ্যালারি",
        label_en="PDP Image Gallery",
        variants=("default", "thumbs_left"),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
        fields=(FieldSpec("enable_zoom", "boolean", default=True),),
    ),
    "pdp_buy_box": SectionSpec(
        type="pdp_buy_box",
        label_bn="বাই বক্স",
        label_en="PDP Buy Box",
        variants=("default", "compact"),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
        fields=(
            FieldSpec("show_delivery_estimate", "boolean", default=True),
            FieldSpec("show_whatsapp_cta", "boolean", default=True),
        ),
    ),
    "pdp_trust_tiles": SectionSpec(
        type="pdp_trust_tiles",
        label_bn="ট্রাস্ট টাইলস",
        label_en="PDP Trust Tiles",
        variants=("default", "inline"),
        allowed_pages=PDP_PAGES,
        max_blocks=4,
        block_fields=(
            FieldSpec("icon", "text", 40, default="local_shipping"),
            FieldSpec("label", "text", 80, default="দ্রুত হোম ডেলিভারি"),
        ),
    ),
    "pdp_highlights": SectionSpec(
        type="pdp_highlights",
        label_bn="মূল বৈশিষ্ট্য",
        label_en="PDP Highlights",
        variants=("default",),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
        fields=(FieldSpec("title", "text", 120, default="মূল বৈশিষ্ট্য"),),
    ),
    "pdp_specs": SectionSpec(
        type="pdp_specs",
        label_bn="স্পেসিফিকেশন",
        label_en="PDP Specs Table",
        variants=("default",),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
        fields=(FieldSpec("title", "text", 120, default="স্পেসিফিকেশন"),),
    ),
    "pdp_tabs": SectionSpec(
        type="pdp_tabs",
        label_bn="প্রোডাক্ট ট্যাবস",
        label_en="PDP Overview / Specs / FAQ / Reviews Tabs",
        variants=("tabs", "accordion"),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
    ),
    "pdp_reviews": SectionSpec(
        type="pdp_reviews",
        label_bn="প্রোডাক্ট রিভিউ",
        label_en="PDP Customer Reviews",
        variants=("default",),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
        fields=(FieldSpec("title", "text", 120, default="ক্রেতাদের রিভিউ"),),
    ),
    "pdp_related": SectionSpec(
        type="pdp_related",
        label_bn="সম্পর্কিত পণ্য",
        label_en="PDP Related Products",
        variants=("grid", "carousel"),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
        fields=(
            FieldSpec("title", "text", 120, default="আরও দেখুন"),
            FieldSpec("limit", "number", default=4),
        ),
    ),
    "pdp_sticky_bar": SectionSpec(
        type="pdp_sticky_bar",
        label_bn="মোবাইল স্টিকি বার",
        label_en="PDP Sticky Mobile Buy Bar",
        variants=("default",),
        allowed_pages=PDP_PAGES,
        max_blocks=0,
        fields=(FieldSpec("cta_text", "text", 48, default="অর্ডার করুন"),),
    ),
}


# ---------------------------------------------------------------------------
# Strict Allow-List HTML Sanitizer, Link Validator, Media Ref Validator
# ---------------------------------------------------------------------------


class _AllowListHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or t not in _ALLOWED_HTML_TAGS:
            return
        if t == "a":
            href = ""
            for k, v in attrs:
                if k.lower() == "href" and v:
                    candidate = v.strip()
                    if _is_safe_href(candidate):
                        href = candidate
                    break
            if href:
                safe_href = html.escape(href, quote=True)
                self._out.append(f'<a href="{safe_href}" rel="noopener noreferrer">')
            else:
                self._out.append("<a>")
        elif t in _VOID_HTML_TAGS:
            self._out.append(f"<{t} />")
        else:
            self._out.append(f"<{t}>")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or t not in _ALLOWED_HTML_TAGS or t in _VOID_HTML_TAGS:
            return
        self._out.append(f"</{t}>")

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0:
            return
        self._out.append(html.escape(data, quote=False))

    def get_html(self) -> str:
        return "".join(self._out).strip()


def _is_safe_href(url: str) -> bool:
    low = url.strip().lower()
    if not low:
        return False
    if low.startswith(("javascript:", "data:", "vbscript:")):
        return False
    return low.startswith(("/", "#", "https://", "mailto:", "tel:"))


def sanitize_rich_text_html(raw: str) -> str:
    if not raw:
        return ""
    trimmed = raw[:_MAX_RICH_TEXT_LEN]
    parser = _AllowListHTMLSanitizer()
    parser.feed(trimmed)
    parser.close()
    return parser.get_html()


def validate_media_ref(url: str | None) -> str:
    if not url:
        return ""
    cleaned = str(url).strip()
    if not cleaned:
        return ""
    if len(cleaned) > 500:
        raise UnprocessableError("Image URL exceeds 500 characters.")
    if cleaned.startswith("/media/"):
        if ".." in cleaned or "\\" in cleaned:
            raise UnprocessableError("Invalid media path.")
        return cleaned
    pub_base = settings.media_public_base_url.strip().rstrip("/")
    if pub_base and cleaned.startswith(f"{pub_base}/"):
        return cleaned
    raise UnprocessableError(
        "Image references must come from Implesia upload storage (/media/...)."
    )


def validate_link_value(link: Any) -> dict[str, str]:
    if link is None or link == "":
        return {"kind": "page_ref", "value": "/", "label": ""}
    if isinstance(link, str):
        val = link.strip()
        if not val:
            return {"kind": "page_ref", "value": "/", "label": ""}
        if val.startswith("https://"):
            return validate_link_value({"kind": "https", "value": val})
        if val.startswith("tel:"):
            return validate_link_value({"kind": "tel", "value": val.removeprefix("tel:")})
        if val.startswith("mailto:"):
            return validate_link_value({"kind": "mailto", "value": val.removeprefix("mailto:")})
        if val.startswith("/"):
            return validate_link_value({"kind": "page_ref", "value": val})
        raise UnprocessableError(f"Unsupported link value: {val[:60]}")

    if not isinstance(link, dict):
        raise UnprocessableError("Link must be an object with kind and value.")

    kind = str(link.get("kind") or "page_ref").strip()
    value = str(link.get("value") or "").strip()
    label = str(link.get("label") or "").strip()[:120]

    if kind not in ("page_ref", "product", "category", "https", "tel", "mailto", "whatsapp"):
        raise UnprocessableError(f"Unsupported link kind '{kind}'.")

    if not value:
        return {"kind": kind, "value": "", "label": label}

    if kind == "page_ref":
        if not value.startswith("/") or ".." in value or value.startswith("//"):
            raise UnprocessableError("Page reference link must start with a single '/'.")
    elif kind in ("product", "category"):
        if not re.match(r"^[a-zA-Z0-9_-]{1,160}$", value):
            raise UnprocessableError(f"Invalid {kind} slug in link.")
    elif kind == "https":
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.netloc:
            raise UnprocessableError("External links must use a valid https:// URL.")
    elif kind == "tel":
        if not _PHONE_RE.match(value):
            raise UnprocessableError("Invalid phone number in tel link.")
    elif kind == "mailto":
        if not _EMAIL_RE.match(value):
            raise UnprocessableError("Invalid email address in mailto link.")
    elif kind == "whatsapp":
        if value.startswith("https://wa.me/") or _PHONE_RE.match(value):
            pass
        else:
            raise UnprocessableError(
                "WhatsApp link must be a phone number or https://wa.me/... URL."
            )

    return {"kind": kind, "value": value[:320], "label": label}


def validate_style_tokens(raw: dict[str, Any] | StyleTokens | None) -> dict[str, Any]:
    tokens = raw if isinstance(raw, StyleTokens) else StyleTokens.model_validate(raw or {})
    for color_field in (
        "primary_color",
        "secondary_color",
        "accent_color",
        "button_color",
        "button_text_color",
        "header_bg",
        "background_color",
    ):
        val = getattr(tokens, color_field)
        if not _HEX_COLOR_RE.match(val):
            raise UnprocessableError(f"Invalid hex color for {color_field}: {val}")
    return tokens.model_dump()


def _validate_field_map(
    raw: dict[str, Any],
    specs: tuple[FieldSpec, ...],
) -> dict[str, Any]:
    spec_by_name = {f.name: f for f in specs}
    out: dict[str, Any] = {}
    for name, fspec in spec_by_name.items():
        if name not in raw:
            out[name] = fspec.default
            continue
        val = raw[name]
        if fspec.kind == "text" or fspec.kind == "textarea":
            text = str(val or "").strip()
            if len(text) > fspec.max_length:
                raise UnprocessableError(f"Field '{name}' exceeds max length {fspec.max_length}.")
            out[name] = text
        elif fspec.kind == "rich_text":
            out[name] = sanitize_rich_text_html(str(val or ""))
        elif fspec.kind == "image":
            out[name] = validate_media_ref(str(val or ""))
        elif fspec.kind == "link":
            out[name] = validate_link_value(val)
        elif fspec.kind == "boolean":
            out[name] = bool(val)
        elif fspec.kind == "number":
            try:
                num = int(val)
            except (TypeError, ValueError) as exc:
                raise UnprocessableError(f"Field '{name}' must be an integer.") from exc
            out[name] = max(1, min(num, 60))
        elif fspec.kind == "select":
            s = str(val or fspec.default)
            if fspec.options and s not in fspec.options:
                raise UnprocessableError(
                    f"Field '{name}' must be one of: {', '.join(fspec.options)}."
                )
            out[name] = s
    return out


def validate_page_sections(
    sections: list[dict[str, Any] | SectionInstance],
    *,
    page_type: PageType,
    max_sections: int,
) -> list[dict[str, Any]]:
    if len(sections) > max_sections:
        raise UnprocessableError(
            f"Page exceeds maximum allowed sections ({max_sections}) for your plan."
        )
    seen_ids: set[str] = set()
    validated: list[dict[str, Any]] = []
    for raw in sections:
        inst = raw if isinstance(raw, SectionInstance) else SectionInstance.model_validate(raw)
        if not _SAFE_KEY_RE.match(inst.id):
            raise UnprocessableError(f"Invalid section id '{inst.id}'.")
        if inst.id in seen_ids:
            raise UnprocessableError(f"Duplicate section id '{inst.id}' on page.")
        seen_ids.add(inst.id)

        spec = SECTION_REGISTRY.get(inst.type)
        if spec is None:
            raise UnprocessableError(f"Unknown section type '{inst.type}'.")
        if page_type not in spec.allowed_pages:
            raise UnprocessableError(
                f"Section '{inst.type}' is not allowed on '{page_type}' pages."
            )
        variant = inst.variant if inst.variant in spec.variants else spec.variants[0]
        if inst.variant != "default" and inst.variant not in spec.variants:
            raise UnprocessableError(f"Invalid variant '{inst.variant}' for section '{inst.type}'.")

        clean_settings = _validate_field_map(inst.settings, spec.fields)
        if len(inst.blocks) > spec.max_blocks:
            raise UnprocessableError(
                f"Section '{inst.type}' allows at most {spec.max_blocks} blocks."
            )
        clean_blocks: list[dict[str, Any]] = []
        if spec.block_fields:
            for idx, blk in enumerate(inst.blocks):
                if not isinstance(blk, dict):
                    raise UnprocessableError("Section block must be an object.")
                b_clean = _validate_field_map(blk, spec.block_fields)
                b_clean["id"] = str(blk.get("id") or f"{inst.id}-b{idx + 1}")[:64]
                clean_blocks.append(b_clean)

        entry: dict[str, Any] = {
            "id": inst.id,
            "type": inst.type,
            "variant": variant,
            "enabled": bool(inst.enabled),
            "settings": clean_settings,
            "blocks": clean_blocks,
        }
        if inst.style is not None:
            style_dump = inst.style.model_dump(mode="json")
            for color_key in ("bg_color", "text_color"):
                cval = str(style_dump.get(color_key) or "").strip()
                if cval and not _HEX_COLOR_RE.match(cval):
                    raise UnprocessableError(f"Invalid hex color for style.{color_key}: {cval}")
                style_dump[color_key] = cval
            bg_img = str(style_dump.get("bg_image_url") or "").strip()
            if bg_img and not (bg_img.startswith("/") or bg_img.startswith("https://")):
                raise UnprocessableError(
                    "Section style.bg_image_url must be a relative path or https:// URL."
                )
            style_dump["bg_image_url"] = bg_img[:500]
            entry["style"] = style_dump
        validated.append(entry)
    return validated


# ---------------------------------------------------------------------------
# Template Presets (Free v1: modern_tech, minimal_boutique, flash_deal)
# ---------------------------------------------------------------------------


def build_default_pdp_sections() -> list[dict[str, Any]]:
    return [
        {
            "id": "pdp_gallery",
            "type": "pdp_gallery",
            "variant": "default",
            "enabled": True,
            "settings": {"enable_zoom": True},
            "blocks": [],
        },
        {
            "id": "pdp_buy_box",
            "type": "pdp_buy_box",
            "variant": "default",
            "enabled": True,
            "settings": {"show_delivery_estimate": True, "show_whatsapp_cta": True},
            "blocks": [],
        },
        {
            "id": "pdp_trust_tiles",
            "type": "pdp_trust_tiles",
            "variant": "default",
            "enabled": True,
            "settings": {},
            "blocks": [],
        },
        {
            "id": "pdp_highlights",
            "type": "pdp_highlights",
            "variant": "default",
            "enabled": True,
            "settings": {"title": "মূল বৈশিষ্ট্য"},
            "blocks": [],
        },
        {
            "id": "pdp_specs",
            "type": "pdp_specs",
            "variant": "default",
            "enabled": True,
            "settings": {"title": "স্পেসিফিকেশন"},
            "blocks": [],
        },
        {
            "id": "pdp_tabs",
            "type": "pdp_tabs",
            "variant": "tabs",
            "enabled": True,
            "settings": {},
            "blocks": [],
        },
        {
            "id": "pdp_reviews",
            "type": "pdp_reviews",
            "variant": "default",
            "enabled": True,
            "settings": {"title": "ক্রেতাদের রিভিউ"},
            "blocks": [],
        },
        {
            "id": "pdp_related",
            "type": "pdp_related",
            "variant": "grid",
            "enabled": True,
            "settings": {"title": "আরও দেখুন", "limit": 4},
            "blocks": [],
        },
        {
            "id": "pdp_sticky_bar",
            "type": "pdp_sticky_bar",
            "variant": "default",
            "enabled": True,
            "settings": {"cta_text": "অর্ডার করুন"},
            "blocks": [],
        },
    ]


TEMPLATE_PRESETS: dict[str, dict[str, Any]] = {
    "modern_tech": {
        "style_tokens": StyleTokens(
            primary_color="#0b5e56",
            secondary_color="#0f172a",
            accent_color="#f59e0b",
            button_color="#0b5e56",
            button_text_color="#ffffff",
            header_bg="#0f172a",
            background_color="#f8fafc",
            font_heading="inter",
            font_body="hind_siliguri",
            radius="md",
            density="comfortable",
            button_style="solid",
            card_style="bordered",
            header_style="classic",
        ).model_dump(),
        "home_sections": [
            {
                "id": "announcement_bar",
                "type": "announcement_bar",
                "variant": "default",
                "enabled": True,
                "settings": {"text": "সারা বাংলাদেশে ক্যাশ অন ডেলিভারি · দ্রুত হোম ডেলিভারি"},
                "blocks": [],
            },
            {
                "id": "hero",
                "type": "hero",
                "variant": "split",
                "enabled": True,
                "settings": {
                    "title": "আধুনিক গ্যাজেট ও ইলেকট্রনিক্সের বিশ্বস্ত ঠিকানা",
                    "subtitle": "যাচাইকৃত অরিজিনাল পণ্য, সহজ ক্যাশ অন ডেলিভারি ও দ্রুত কুরিয়ার সার্ভিস।",
                    "cta_text": "এখনই কিনুন",
                    "cta_link": {"kind": "page_ref", "value": "/products", "label": ""},
                },
                "blocks": [],
            },
            {
                "id": "trust_strip",
                "type": "trust_strip",
                "variant": "cards",
                "enabled": True,
                "settings": {"title": "কেন আমাদের থেকে কিনবেন"},
                "blocks": [
                    {
                        "icon": "local_shipping",
                        "title": "দ্রুত ডেলিভারি",
                        "subtitle": "সারা বাংলাদেশে ২৪–৭২ ঘন্টায়",
                    },
                    {"icon": "verified", "title": "যাচাইকৃত পণ্য", "subtitle": "মান পরীক্ষা করে পাঠানো হয়"},
                    {
                        "icon": "payments",
                        "title": "ক্যাশ অন ডেলিভারি",
                        "subtitle": "পণ্য হাতে পেয়ে টাকা দিন",
                    },
                ],
            },
            {
                "id": "category_strip",
                "type": "category_strip",
                "variant": "strip",
                "enabled": True,
                "settings": {"title": "ক্যাটাগরি অনুযায়ী দেখুন"},
                "blocks": [],
            },
            {
                "id": "featured_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "ফিচার্ড কালেকশন", "source": "featured", "limit": 8},
                "blocks": [],
            },
            {
                "id": "best_selling",
                "type": "product_grid",
                "variant": "carousel",
                "enabled": True,
                "settings": {"title": "বেস্ট সেলিং গ্যাজেট", "source": "best_selling", "limit": 8},
                "blocks": [],
            },
            {
                "id": "promo_banner",
                "type": "promo_banner",
                "variant": "default",
                "enabled": True,
                "settings": {"title": "সারা বাংলাদেশে নির্ভরযোগ্য হোম ডেলিভারি"},
                "blocks": [],
            },
            {
                "id": "all_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "সকল পণ্য", "source": "all", "limit": 12},
                "blocks": [],
            },
            {
                "id": "real_reviews",
                "type": "real_reviews",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "কাস্টমারদের মতামত", "limit": 6},
                "blocks": [],
            },
            {
                "id": "faq",
                "type": "faq",
                "variant": "accordion",
                "enabled": True,
                "settings": {"title": "সাধারণ প্রশ্নোত্তর"},
                "blocks": [
                    {
                        "question": "কত দিনে ডেলিভারি পাবো?",
                        "answer": (
                            "ঢাকার ভিতরে ২৪–৪৮ ঘন্টা এবং ঢাকার বাইরে ২–৪ কার্যদিবসের মধ্যে ডেলিভারি করা হয়।"
                        ),
                    },
                    {
                        "question": "ক্যাশ অন ডেলিভারি সুবিধা আছে কি?",
                        "answer": "হ্যাঁ, সারা বাংলাদেশে ক্যাশ অন ডেলিভারিতে অর্ডার করতে পারবেন।",
                    },
                ],
            },
            {
                "id": "contact_cta",
                "type": "contact_cta",
                "variant": "whatsapp",
                "enabled": True,
                "settings": {
                    "title": "কোনো প্রশ্ন আছে? সরাসরি কথা বলুন",
                    "subtitle": "WhatsApp-এ মেসেজ দিন, আমাদের টিম দ্রুত উত্তর দেবে।",
                },
                "blocks": [],
            },
        ],
    },
    "minimal_boutique": {
        "style_tokens": StyleTokens(
            primary_color="#18181b",
            secondary_color="#3f3f46",
            accent_color="#a16207",
            button_color="#18181b",
            button_text_color="#ffffff",
            header_bg="#ffffff",
            background_color="#fafaf9",
            font_heading="playfair",
            font_body="hind_siliguri",
            radius="sm",
            density="spacious",
            button_style="outline",
            card_style="flat",
            header_style="centered",
        ).model_dump(),
        "home_sections": [
            {
                "id": "hero",
                "type": "hero",
                "variant": "full_bleed",
                "enabled": True,
                "settings": {
                    "title": "সিম্পল ও এলিগ্যান্ট কালেকশন",
                    "subtitle": "প্রতিদিনের ব্যবহারের জন্য বাছাইকৃত প্রিমিয়াম পণ্য।",
                    "cta_text": "কালেকশন দেখুন",
                    "cta_link": {"kind": "page_ref", "value": "/products", "label": ""},
                },
                "blocks": [],
            },
            {
                "id": "trust_strip",
                "type": "trust_strip",
                "variant": "default",
                "enabled": True,
                "settings": {"title": "আমাদের প্রতিশ্রুতি"},
                "blocks": [
                    {"icon": "verified", "title": "বাছাইকৃত মান", "subtitle": "প্রতিটি পণ্য যাচাইকৃত"},
                    {
                        "icon": "local_shipping",
                        "title": "নিরাপদ প্যাকেজিং",
                        "subtitle": "সারা দেশে হোম ডেলিভারি",
                    },
                ],
            },
            {
                "id": "featured_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "নির্বাচিত পণ্য", "source": "featured", "limit": 6},
                "blocks": [],
            },
            {
                "id": "category_strip",
                "type": "category_strip",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "ক্যাটাগরি"},
                "blocks": [],
            },
            {
                "id": "all_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "আমাদের কালেকশন", "source": "all", "limit": 12},
                "blocks": [],
            },
            {
                "id": "real_reviews",
                "type": "real_reviews",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "ক্রেতাদের অভিজ্ঞতা", "limit": 4},
                "blocks": [],
            },
            {
                "id": "faq",
                "type": "faq",
                "variant": "accordion",
                "enabled": True,
                "settings": {"title": "জিজ্ঞাসা ও উত্তর"},
                "blocks": [
                    {
                        "question": "পণ্য রিটার্ন বা এক্সচেঞ্জ করা যাবে কি?",
                        "answer": "ডেলিভারির পর কোনো ত্রুটি থাকলে আমাদের রিটার্ন নীতিমালা অনুযায়ী সহায়তা পাবেন।",
                    },
                ],
            },
            {
                "id": "contact_cta",
                "type": "contact_cta",
                "variant": "default",
                "enabled": True,
                "settings": {
                    "title": "আমাদের সাথে যোগাযোগ করুন",
                    "subtitle": "যেকোনো তথ্যের জন্য মেসেজ বা কল করুন।",
                },
                "blocks": [],
            },
        ],
    },
    "flash_deal": {
        "style_tokens": StyleTokens(
            primary_color="#dc2626",
            secondary_color="#111827",
            accent_color="#f97316",
            button_color="#dc2626",
            button_text_color="#ffffff",
            header_bg="#ffffff",
            background_color="#fff7ed",
            font_heading="plus_jakarta",
            font_body="hind_siliguri",
            radius="lg",
            density="compact",
            button_style="pill",
            card_style="elevated",
            header_style="classic",
        ).model_dump(),
        "home_sections": [
            {
                "id": "announcement_bar",
                "type": "announcement_bar",
                "variant": "accent",
                "enabled": True,
                "settings": {"text": "সীমিত সময়ের ফ্ল্যাশ অফার! সারা বাংলাদেশে ক্যাশ অন ডেলিভারি।"},
                "blocks": [],
            },
            {
                "id": "hero",
                "type": "hero",
                "variant": "slider",
                "enabled": True,
                "settings": {
                    "title": "আজকের সেরা ফ্ল্যাশ ডিল",
                    "subtitle": "সীমিত স্টক — এখনই অর্ডার করে নিশ্চিত করুন সেরা ছাড়।",
                    "cta_text": "অফার নিন",
                    "cta_link": {"kind": "page_ref", "value": "/products", "label": ""},
                },
                "blocks": [
                    {
                        "title": "আজকের ফ্ল্যাশ সেল",
                        "subtitle": "সেরা গ্যাজেটে বিশেষ ডিসকাউন্ট",
                        "cta_text": "এখনই কিনুন",
                        "cta_link": {"kind": "page_ref", "value": "/products", "label": ""},
                    },
                    {
                        "title": "ক্যাশ অন ডেলিভারি",
                        "subtitle": "কোনো অগ্রিম ছাড়াই অর্ডার করুন",
                        "cta_text": "সব পণ্য দেখুন",
                        "cta_link": {"kind": "page_ref", "value": "/products", "label": ""},
                    },
                ],
            },
            {
                "id": "featured_products",
                "type": "product_grid",
                "variant": "carousel",
                "enabled": True,
                "settings": {"title": "হট ডিলস", "source": "featured", "limit": 8},
                "blocks": [],
            },
            {
                "id": "promo_banner",
                "type": "promo_banner",
                "variant": "countdown",
                "enabled": True,
                "settings": {"title": "আজকের সেরা ছাড় — স্টক সীমিত"},
                "blocks": [],
            },
            {
                "id": "category_strip",
                "type": "category_strip",
                "variant": "strip",
                "enabled": True,
                "settings": {"title": "অফার ক্যাটাগরি"},
                "blocks": [],
            },
            {
                "id": "all_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "সকল অফার পণ্য", "source": "all", "limit": 12},
                "blocks": [],
            },
            {
                "id": "trust_strip",
                "type": "trust_strip",
                "variant": "compact",
                "enabled": True,
                "settings": {"title": "১০০% নিরাপদ শপিং"},
                "blocks": [
                    {"icon": "bolt", "title": "দ্রুত ডিসপ্যাচ", "subtitle": "কনফার্মের পর দ্রুত পাঠানো হয়"},
                    {
                        "icon": "payments",
                        "title": "ক্যাশ অন ডেলিভারি",
                        "subtitle": "পণ্য দেখে পেমেন্ট করুন",
                    },
                ],
            },
            {
                "id": "real_reviews",
                "type": "real_reviews",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "কাস্টমার রিভিউ", "limit": 6},
                "blocks": [],
            },
            {
                "id": "contact_cta",
                "type": "contact_cta",
                "variant": "whatsapp",
                "enabled": True,
                "settings": {
                    "title": "অর্ডারে সাহায্য লাগবে?",
                    "subtitle": "WhatsApp-এ সরাসরি মেসেজ করুন।",
                },
                "blocks": [],
            },
        ],
    },
    "mega_store": {
        "style_tokens": StyleTokens(
            primary_color="#1e3a8a",
            secondary_color="#0f172a",
            accent_color="#ea580c",
            button_color="#1e3a8a",
            button_text_color="#ffffff",
            header_bg="#ffffff",
            background_color="#f1f5f9",
            font_heading="plus_jakarta",
            font_body="hind_siliguri",
            radius="md",
            density="compact",
            button_style="solid",
            card_style="bordered",
            header_style="classic",
        ).model_dump(),
        "home_sections": [
            {
                "id": "announcement_bar",
                "type": "announcement_bar",
                "variant": "accent",
                "enabled": True,
                "settings": {"text": "মেগা স্টোর — হাজারো যাচাইকৃত পণ্য, দ্রুত ক্যাশ অন ডেলিভারি"},
                "blocks": [],
            },
            {
                "id": "hero",
                "type": "hero",
                "variant": "split",
                "enabled": True,
                "settings": {
                    "title": "এক ছাদের নিচে সব প্রিমিয়াম গ্যাজেট",
                    "subtitle": "ক্যাটাগরি অনুযায়ী খুঁজুন, তুলনা করুন এবং নিশ্চিন্তে অর্ডার করুন।",
                    "cta_text": "সব ক্যাটাগরি দেখুন",
                    "cta_link": {"kind": "page_ref", "value": "/products", "label": ""},
                },
                "blocks": [],
            },
            {
                "id": "category_strip",
                "type": "category_strip",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "মেগা ক্যাটাগরি কালেকশন"},
                "blocks": [],
            },
            {
                "id": "featured_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "সেরা ডিল ও ফিচার্ড পণ্য", "source": "featured", "limit": 8},
                "blocks": [],
            },
            {
                "id": "best_selling",
                "type": "product_grid",
                "variant": "carousel",
                "enabled": True,
                "settings": {"title": "সর্বাধিক বিক্রিত", "source": "best_selling", "limit": 8},
                "blocks": [],
            },
            {
                "id": "promo_banner",
                "type": "promo_banner",
                "variant": "default",
                "enabled": True,
                "settings": {"title": "বাল্ক ও কর্পোরেট অর্ডারে বিশেষ ছাড়"},
                "blocks": [],
            },
            {
                "id": "all_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "সকল পণ্য", "source": "all", "limit": 16},
                "blocks": [],
            },
            {
                "id": "trust_strip",
                "type": "trust_strip",
                "variant": "cards",
                "enabled": True,
                "settings": {"title": "মেগা স্টোরের নিশ্চয়তা"},
                "blocks": [
                    {"icon": "verified", "title": "অরিজিনাল গ্যারান্টি", "subtitle": "মান যাচাইকৃত"},
                    {
                        "icon": "local_shipping",
                        "title": "সারা দেশে ডেলিভারি",
                        "subtitle": "২৪–৭২ ঘন্টায়",
                    },
                    {
                        "icon": "support_agent",
                        "title": "ডেডিকেটেড সাপোর্ট",
                        "subtitle": "প্রতিদিন সকাল ১০–রাত ১০",
                    },
                ],
            },
            {
                "id": "real_reviews",
                "type": "real_reviews",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "ক্রেতাদের রিভিউ", "limit": 6},
                "blocks": [],
            },
            {
                "id": "contact_cta",
                "type": "contact_cta",
                "variant": "whatsapp",
                "enabled": True,
                "settings": {"title": "সরাসরি অর্ডার বা তথ্যের জন্য মেসেজ করুন"},
                "blocks": [],
            },
        ],
    },
    "brand_showcase": {
        "style_tokens": StyleTokens(
            primary_color="#14532d",
            secondary_color="#1c1917",
            accent_color="#b45309",
            button_color="#14532d",
            button_text_color="#ffffff",
            header_bg="#ffffff",
            background_color="#fafaf9",
            font_heading="playfair",
            font_body="hind_siliguri",
            radius="sm",
            density="spacious",
            button_style="outline",
            card_style="flat",
            header_style="centered",
        ).model_dump(),
        "home_sections": [
            {
                "id": "hero",
                "type": "hero",
                "variant": "full_bleed",
                "enabled": True,
                "settings": {
                    "title": "আমাদের ব্র্যান্ড, আপনার আস্থা",
                    "subtitle": "এলিগ্যান্ট ডিজাইন ও বাছাইকৃত প্রিমিয়াম কালেকশন।",
                    "cta_text": "কালেকশন এক্সপ্লোর করুন",
                    "cta_link": {"kind": "page_ref", "value": "/products", "label": ""},
                },
                "blocks": [],
            },
            {
                "id": "brand_story",
                "type": "image_with_text",
                "variant": "default",
                "enabled": True,
                "settings": {
                    "title": "আমাদের গল্প",
                    "body_html": "<p>প্রতিটি পণ্য যত্নসহকারে বাছাই ও মান পরীক্ষা করে আপনার হাতে পৌঁছে দিই।</p>",
                },
                "blocks": [],
            },
            {
                "id": "featured_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "সিগনেচার কালেকশন", "source": "featured", "limit": 6},
                "blocks": [],
            },
            {
                "id": "all_products",
                "type": "product_grid",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "সম্পূর্ণ কালেকশন", "source": "all", "limit": 12},
                "blocks": [],
            },
            {
                "id": "trust_strip",
                "type": "trust_strip",
                "variant": "default",
                "enabled": True,
                "settings": {"title": "ব্র্যান্ড প্রমিস"},
                "blocks": [
                    {
                        "icon": "verified",
                        "title": "প্রিমিয়াম কোয়ালিটি",
                        "subtitle": "প্রতিটি পণ্য পরীক্ষিত",
                    },
                    {"icon": "payments", "title": "সহজ পেমেন্ট", "subtitle": "ক্যাশ অন ডেলিভারি"},
                ],
            },
            {
                "id": "real_reviews",
                "type": "real_reviews",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "ক্রেতাদের অভিজ্ঞতা", "limit": 4},
                "blocks": [],
            },
            {
                "id": "contact_cta",
                "type": "contact_cta",
                "variant": "default",
                "enabled": True,
                "settings": {"title": "আমাদের সাথে যোগাযোগ করুন"},
                "blocks": [],
            },
        ],
    },
}
