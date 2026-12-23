import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from urllib.parse import unquote, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.models.product import ProductBadge, SpecGroup, StockStatus
from app.schemas.badge import MAX_PER_PRODUCT, BadgeRef, PublicBadge
from app.schemas.category import CategoryRef
from app.schemas.pricing import (
    DEFAULT_MAX_QUANTITY,
    MAX_TIERS,
    QUANTITY_CEILING,
    Percent,
    ProductPricing,
    QuantityTier,
    clean_tiers,
)

_ROW_ID = re.compile(r"[a-z0-9-]{1,40}")
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_BIDI = dict.fromkeys(map(ord, "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"), None)

SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
MAX_PRICE = 10_000_000
MAX_QUANTITY = 1_000_000


def _cost_json(value: Decimal) -> float:
    return float(value)


# Wholesale cost in taka. Two decimal places, never negative. JSON number, or null when unset.
CostPrice = Annotated[
    Decimal,
    Field(ge=0, max_digits=12, decimal_places=2),
    PlainSerializer(_cost_json, return_type=float, when_used="json"),
]

DEFAULT_STOCK_LABEL = "স্টকে আছে"
DEFAULT_QUALITY_TITLE = "কোয়ালিটি চেকড প্রোডাক্ট"
DEFAULT_QUALITY_BODY = (
    "প্রতিটি প্রোডাক্ট ডেলিভারির আগে পরীক্ষা করা হয়, যাতে আপনার হাতে পৌঁছায় সম্পূর্ণ কার্যকর একটি আইটেম।"
)

AdminSort = Literal[
    "catalog",
    "name-asc",
    "name-desc",
    "price-asc",
    "price-desc",
    "stock-asc",
    "stock-desc",
]
CatalogSort = Literal["popularity", "price-asc", "price-desc", "newest"]
CatalogView = Literal["featured", "latest", "new"]
Visibility = Literal["live", "hidden"]
# A gallery item is a photo, an uploaded video, or a YouTube video. Older items have no kind.
MediaKind = Literal["image", "video", "youtube"]

_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_YOUTUBE_HOSTS = frozenset({"youtube.com", "youtube-nocookie.com", "youtu.be"})
_YOUTUBE_PATHS = frozenset({"shorts", "embed", "live", "v"})
VIDEO_SUFFIXES = (".mp4", ".webm")


def youtube_id(value: str) -> str:
    """The 11-character id from a bare id or a watch, youtu.be, shorts, or embed link."""
    text = value.strip()
    if _YOUTUBE_ID.fullmatch(text):
        return text
    if len(text) > 300 or any(ch.isspace() for ch in text):
        raise ValueError("YouTube link is not valid")
    parsed = urlsplit(text if "://" in text else f"https://{text}")
    host = (parsed.hostname or "").lower()
    for prefix in ("www.", "m.", "music."):
        host = host.removeprefix(prefix)
    if parsed.scheme not in {"http", "https"} or host not in _YOUTUBE_HOSTS:
        raise ValueError("YouTube link is not valid")
    parts = [part for part in parsed.path.split("/") if part]
    found = ""
    if host == "youtu.be":
        found = parts[0] if parts else ""
    elif parts == ["watch"]:
        for pair in parsed.query.split("&"):
            key, _, val = pair.partition("=")
            if key == "v":
                found = val
                break
    elif len(parts) >= 2 and parts[0] in _YOUTUBE_PATHS:
        found = parts[1]
    if not _YOUTUBE_ID.fullmatch(found):
        raise ValueError("YouTube link is not valid")
    return found


SEO_TITLE_MAX = 120
SEO_DESCRIPTION_MAX = 320
SEO_KEYWORDS_MAX = 500


def clean_slug(value: str) -> str:
    text = value.strip().lower()
    if not _SLUG.fullmatch(text) or len(text) > 160:
        raise ValueError("Slug must use lowercase letters, numbers, and hyphens")
    return text


def clean_product_sku(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.translate(_BIDI).strip()
    if not text:
        return None
    if len(text) > 64:
        raise ValueError("Product SKU must be 64 characters or fewer")
    if any(ord(ch) < 32 for ch in text):
        raise ValueError("Product SKU contains invalid characters")
    return text


def clean_dropship_notes(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.translate(_BIDI).strip()
    if not text:
        return None
    if len(text) > 500:
        raise ValueError("Partner selling note must be 500 characters or fewer")
    return text


def validate_dropship_suggested_bounds(
    *,
    dropship_price: int | None,
    dropship_suggested_price: int | None,
    min_sell_price: int | None,
    max_sell_price: int | None,
) -> None:
    if dropship_suggested_price is None:
        return
    if dropship_price is not None and dropship_suggested_price < dropship_price:
        raise ValueError("Suggested selling price must be at least the wholesale dropship price")
    if min_sell_price is not None and dropship_suggested_price < min_sell_price:
        raise ValueError("Suggested selling price cannot be below the minimum selling price")
    if max_sell_price is not None and dropship_suggested_price > max_sell_price:
        raise ValueError("Suggested selling price cannot exceed the maximum selling price")


def clean_keywords(value: str) -> str:
    """Comma-separated keywords: each one tidied, blanks and repeats dropped."""
    seen: dict[str, str] = {}
    for part in value.replace("،", ",").split(","):
        word = clean_line(part, SEO_KEYWORDS_MAX)
        if word and word.lower() not in seen:
            seen[word.lower()] = word
    text = ", ".join(seen.values())
    if len(text) > SEO_KEYWORDS_MAX:
        raise ValueError(f"Must be at most {SEO_KEYWORDS_MAX} characters")
    return text


def _category_slug(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip().lower()
    if not _SLUG.fullmatch(text) or len(text) > 80:
        raise ValueError("Category must be a slug such as gadgets")
    return text


def clean_line(value: str, max_length: int) -> str:
    text = "".join(ch for ch in value.replace("\x00", "").translate(_BIDI) if ch >= " ")
    text = " ".join(text.split())
    if len(text) > max_length:
        raise ValueError(f"Must be at most {max_length} characters")
    return text


def clean_block(value: str, max_length: int) -> str:
    text = value.replace("\x00", "").translate(_BIDI).replace("\r\n", "\n").replace("\r", "\n")
    kept = "".join(ch for ch in text if ch == "\n" or ch >= " ")
    collapsed = "\n".join(line.rstrip() for line in kept.split("\n")).strip()
    if len(collapsed) > max_length:
        raise ValueError(f"Must be at most {max_length} characters")
    return collapsed


def clean_media_ref(value: str) -> str:
    """Allow a site path or an https URL. Reject scripts, data URLs, and traversal."""
    text = value.strip().translate(_BIDI).replace("\x00", "")
    if not text:
        return ""
    if any(ch.isspace() for ch in text) or "\\" in text:
        raise ValueError("Image address is not allowed")
    if len(text) > 2048:
        raise ValueError("Image address is too long")

    decoded = unquote(unquote(text))
    lowered = decoded.lower()
    if lowered.startswith(("javascript:", "data:", "vbscript:", "file:", "blob:")):
        raise ValueError("Image address is not allowed")
    if ".." in decoded.split("/"):
        raise ValueError("Image address is not allowed")

    if text.startswith("/"):
        if text.startswith("//"):
            raise ValueError("Image address is not allowed")
        return text

    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower()
    local = host in {"localhost", "127.0.0.1"}
    if parsed.scheme == "https" or (parsed.scheme == "http" and local):
        if parsed.username or parsed.password or not host:
            raise ValueError("Image address is not allowed")
        return text
    raise ValueError("Image address must be a site path or an https URL")


def _row_id(prefix: str, value: object) -> str:
    if isinstance(value, str) and _ROW_ID.fullmatch(value):
        return value
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _lines(items: list[str], max_length: int) -> list[str]:
    cleaned: list[str] = []
    for item in items:
        text = clean_line(item, max_length)
        if text:
            cleaned.append(text)
    return cleaned


class GalleryImage(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    id: str = ""
    kind: MediaKind = "image"
    src: str = ""
    # YouTube items only. A full link is accepted and stored as the id.
    youtube_id: str = ""
    alt: str = ""
    # Videos and YouTube items only: an optional custom thumbnail image (/media/...).
    thumbnail: str = ""

    @field_validator("youtube_id")
    @classmethod
    def _youtube(cls, value: str) -> str:
        return youtube_id(value) if value.strip() else ""

    @model_validator(mode="after")
    def _media(self) -> Self:
        if self.kind == "image":
            self.thumbnail = ""
        if self.kind == "youtube":
            if not self.youtube_id:
                raise ValueError("YouTube link is not valid")
            self.src = ""
            return self
        self.youtube_id = ""
        video_path = urlsplit(self.src).path.lower() if self.kind == "video" else ""
        if video_path and not video_path.endswith(VIDEO_SUFFIXES):
            raise ValueError("Video must be an MP4 or WEBM file")
        return self

    @field_validator("id", mode="before")
    @classmethod
    def _id(cls, value: object) -> str:
        return _row_id("gallery", value)

    @field_validator("src", "thumbnail")
    @classmethod
    def _src(cls, value: str) -> str:
        return clean_media_ref(value)

    @field_validator("alt")
    @classmethod
    def _alt(cls, value: str) -> str:
        return clean_line(value, 300)


class SpecRow(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    id: str = ""
    label: str = ""
    value: str = ""
    group: SpecGroup = SpecGroup.GENERAL

    @field_validator("id", mode="before")
    @classmethod
    def _id(cls, value: object) -> str:
        return _row_id("spec", value)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        return clean_line(value, 80)

    @field_validator("value")
    @classmethod
    def _value(cls, value: str) -> str:
        return clean_line(value, 240)


_SWATCH = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")
OptionKind = Literal["color", "size", "text"]


class OptionChoice(BaseModel):
    """The value a customer picked. The server looks up the label."""

    model_config = ConfigDict(extra="forbid")

    group_id: str = Field(min_length=1, max_length=40)
    value_id: str = Field(min_length=1, max_length=40)


class SelectedOption(BaseModel):
    name: str
    label: str
    swatch: str = ""


class OptionValue(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    id: str = ""
    label: str = ""
    swatch: str = ""

    @field_validator("id", mode="before")
    @classmethod
    def _id(cls, value: object) -> str:
        return _row_id("value", value)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        return clean_line(value, 40)

    @field_validator("swatch")
    @classmethod
    def _swatch(cls, value: str) -> str:
        text = value.strip()
        if not text:
            return ""
        if not _SWATCH.fullmatch(text):
            raise ValueError("Color must be a hex color like #111827")
        return text.lower()


class ProductOption(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    id: str = ""
    name: str = ""
    kind: OptionKind = "text"
    values: list[OptionValue] = Field(default_factory=list, max_length=20)

    @field_validator("id", mode="before")
    @classmethod
    def _id(cls, value: object) -> str:
        return _row_id("option", value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_line(value, 40)


class FaqRow(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    id: str = ""
    question: str = ""
    answer: str = ""

    @field_validator("id", mode="before")
    @classmethod
    def _id(cls, value: object) -> str:
        return _row_id("faq", value)

    @field_validator("question")
    @classmethod
    def _question(cls, value: str) -> str:
        return clean_line(value, 240)

    @field_validator("answer")
    @classmethod
    def _answer(cls, value: str) -> str:
        return clean_block(value, 2000)


class ProductContent(BaseModel):
    """Copy the product page renders. Price and stock status live on the product row."""

    model_config = ConfigDict(extra="forbid", validate_default=True)

    tagline: str = ""
    description: str = ""
    stock_label: str = DEFAULT_STOCK_LABEL
    unit_label: str = ""
    image_alt: str = ""
    quality_image_src: str = ""
    quality_image_alt: str = ""
    gallery: list[GalleryImage] = Field(default_factory=list, max_length=12)
    highlights: list[str] = Field(default_factory=list, max_length=30)
    suitable_for: list[str] = Field(default_factory=list, max_length=30)
    package_items: list[str] = Field(default_factory=list, max_length=30)
    how_to_use: list[str] = Field(default_factory=list, max_length=30)
    story_heading: str = ""
    story_body: str = ""
    story_bullets: list[str] = Field(default_factory=list, max_length=20)
    quality_title: str = DEFAULT_QUALITY_TITLE
    quality_body: str = DEFAULT_QUALITY_BODY
    specs: list[SpecRow] = Field(default_factory=list, max_length=40)
    faqs: list[FaqRow] = Field(default_factory=list, max_length=20)
    options: list[ProductOption] = Field(default_factory=list, max_length=6)

    @field_validator("tagline")
    @classmethod
    def _tagline(cls, value: str) -> str:
        return clean_line(value, 300)

    @field_validator("story_heading", "quality_title")
    @classmethod
    def _headings(cls, value: str) -> str:
        return clean_line(value, 200)

    @field_validator("stock_label")
    @classmethod
    def _stock_label(cls, value: str) -> str:
        return clean_line(value, 80)

    @field_validator("unit_label")
    @classmethod
    def _unit(cls, value: str) -> str:
        return clean_line(value, 40)

    @field_validator("image_alt", "quality_image_alt")
    @classmethod
    def _image_alt(cls, value: str) -> str:
        return clean_line(value, 300)

    @field_validator("quality_image_src")
    @classmethod
    def _quality_image(cls, value: str) -> str:
        return clean_media_ref(value)

    @field_validator("description", "story_body", "quality_body")
    @classmethod
    def _blocks(cls, value: str, info: ValidationInfo) -> str:
        limit = 2000 if info.field_name == "quality_body" else 8000
        return clean_block(value, limit)

    @field_validator("highlights", "suitable_for", "package_items", "how_to_use")
    @classmethod
    def _highlight_lines(cls, items: list[str]) -> list[str]:
        return _lines(items, 300)

    @field_validator("story_bullets")
    @classmethod
    def _bullets(cls, items: list[str]) -> list[str]:
        return _lines(items, 300)

    @field_validator("gallery")
    @classmethod
    def _gallery(cls, items: list[GalleryImage]) -> list[GalleryImage]:
        return [item for item in items if item.src or item.youtube_id]

    @field_validator("specs")
    @classmethod
    def _specs(cls, items: list[SpecRow]) -> list[SpecRow]:
        return [item for item in items if item.label and item.value]

    @field_validator("faqs")
    @classmethod
    def _faqs(cls, items: list[FaqRow]) -> list[FaqRow]:
        return [item for item in items if item.question and item.answer]

    @field_validator("options")
    @classmethod
    def _options(cls, items: list[ProductOption]) -> list[ProductOption]:
        kept: list[ProductOption] = []
        seen: set[str] = set()
        for item in items:
            values = [value for value in item.values if value.label]
            if not item.name or not values:
                continue
            key = item.name.casefold()
            if key in seen:
                raise ValueError("Option names must be different")
            seen.add(key)
            kept.append(item.model_copy(update={"values": values}))
        return kept


MAX_VARIANTS = 100


class SupplierRef(BaseModel):
    id: uuid.UUID
    name: str


class VariantInput(BaseModel):
    """One variant as the dashboard sends it. `id` is set when editing an existing variant."""

    model_config = ConfigDict(extra="forbid", validate_default=True)

    id: uuid.UUID | None = None
    options: dict[str, str] = Field(min_length=1, max_length=6)
    sku: str = ""
    price: int = Field(ge=0, le=MAX_PRICE)
    compare_at_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    cost_price: CostPrice | None = None
    quantity: int | None = Field(default=None, ge=0, le=MAX_QUANTITY)
    weight_grams: int | None = Field(default=None, ge=0, le=500_000)
    dropship_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    is_active: bool = True

    @field_validator("options")
    @classmethod
    def _options(cls, value: dict[str, str]) -> dict[str, str]:
        for group_id, value_id in value.items():
            if not _ROW_ID.fullmatch(group_id) or not _ROW_ID.fullmatch(value_id):
                raise ValueError("Option ids are not valid")
        return value

    @field_validator("sku")
    @classmethod
    def _sku(cls, value: str) -> str:
        text = clean_line(value, 64)
        if any(ch in text for ch in "|="):
            raise ValueError("SKU cannot contain | or =")
        return text

    @model_validator(mode="after")
    def _prices(self) -> Self:
        if self.compare_at_price is not None and self.compare_at_price < self.price:
            raise ValueError("Compare-at price must be at least the selling price")
        return self


class VariantRead(BaseModel):
    id: uuid.UUID
    options: dict[str, str]
    label: str
    sku: str
    price: int
    compare_at_price: int | None
    cost_price: CostPrice | None = None
    quantity: int | None
    weight_grams: int | None = None
    dropship_price: int | None = None
    is_active: bool
    sort_order: int


class PublicVariant(BaseModel):
    """What a shopper may see: whether it can be bought now and the most per order line
    (min(order limit, stock); stock shows only when it is below the limit)."""

    id: uuid.UUID
    options: dict[str, str]
    label: str
    price: int
    compare_at_price: int | None
    weight_grams: int | None = None
    available: bool
    max_quantity: int


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    title: str
    subtitle: str = ""
    # Assign by id (preferred) or by slug. The slug form keeps `gadgets` / `fashion` working.
    category_id: uuid.UUID | None = None
    category: str | None = Field(default=None, max_length=80)
    # Optional primary supplier for admin catalog/purchasing. Never public.
    supplier_id: uuid.UUID | None = None
    # Required to publish. A draft (`published: false`) may leave it out; it is stored as 0.
    price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    compare_at_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    # What the shop paid. Omitted or null = unknown. Editor and above only; never public.
    cost_price: CostPrice | None = None
    # Preferred over price/compare_at_price: the regular price and the base discount %.
    # The server works out the selling price (`price`) and keeps `compare_at_price` = regular.
    regular_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    base_discount_percent: Percent | None = None
    # Quantity discounts: the store-wide tiers, or this product's own `tiers`.
    tier_mode: Literal["global", "custom"] = "global"
    tiers: list[QuantityTier] = Field(default_factory=list, max_length=MAX_TIERS)
    quantity: int | None = Field(default=None, ge=0, le=MAX_QUANTITY)
    weight_grams: int | None = Field(default=None, le=500_000)
    allow_dropshipping: bool = False
    dropship_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    dropship_suggested_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    dropship_notes: str | None = Field(default=None, max_length=500)
    min_sell_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    max_sell_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    status: StockStatus = StockStatus.AVAILABLE
    # Legacy single badge. Prefer `badge_ids`; when only `badge_ids` is sent, `badge` is
    # derived from the built-in badges among them.
    badge: ProductBadge | None = None
    # Badges to show, in this order. Omitted = none (or the legacy `badge` alone).
    badge_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_PER_PRODUCT)
    image_src: str = ""
    featured: bool = False
    published: bool = False
    slug: str | None = None
    sku: str | None = Field(default=None, max_length=64)
    # Search snippet overrides. Empty = fall back to the title and the description.
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    content: ProductContent = Field(default_factory=ProductContent)
    min_order_quantity: int = Field(1, ge=1, le=QUANTITY_CEILING)
    max_order_quantity: int | None = Field(default=None, ge=1, le=QUANTITY_CEILING)
    variants: list[VariantInput] = Field(default_factory=list, max_length=MAX_VARIANTS)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        text = clean_line(value, 200)
        if not text:
            raise ValueError("Product name is required")
        return text

    @field_validator("weight_grams")
    @classmethod
    def _weight_grams(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("Product weight in grams must be greater than 0")
        return value

    @field_validator("subtitle")
    @classmethod
    def _subtitle(cls, value: str) -> str:
        return clean_line(value, 300)

    @field_validator("image_src")
    @classmethod
    def _image(cls, value: str) -> str:
        return clean_media_ref(value)

    @field_validator("slug")
    @classmethod
    def _slug(cls, value: str | None) -> str | None:
        return None if value is None else clean_slug(value)

    @field_validator("sku")
    @classmethod
    def _sku(cls, value: str | None) -> str | None:
        return clean_product_sku(value)

    @field_validator("dropship_notes")
    @classmethod
    def _dropship_notes(cls, value: str | None) -> str | None:
        return clean_dropship_notes(value)

    @field_validator("seo_title")
    @classmethod
    def _seo_title(cls, value: str) -> str:
        return clean_line(value, SEO_TITLE_MAX)

    @field_validator("seo_description")
    @classmethod
    def _seo_description(cls, value: str) -> str:
        return clean_line(value, SEO_DESCRIPTION_MAX)

    @field_validator("seo_keywords")
    @classmethod
    def _seo_keywords(cls, value: str) -> str:
        return clean_keywords(value)

    @field_validator("category")
    @classmethod
    def _category(cls, value: str | None) -> str | None:
        return _category_slug(value)

    @model_validator(mode="after")
    def _prices(self) -> Self:
        # A draft needs only its name. Price and category are required to publish; values
        # that were given are still checked, since the table's own constraints need them.
        self.tiers = clean_tiers(self.tiers)
        price = self.price if self.price is not None else 0
        if (
            self.regular_price is None
            and self.compare_at_price is not None
            and self.compare_at_price < price
        ):
            raise ValueError("Compare-at price must be at least the selling price")
        if (
            self.published
            and self.price is None
            and self.regular_price is None
            and not self.variants
        ):
            raise ValueError("Price is required")
        if self.published and self.category_id is None and self.category is None:
            raise ValueError("Choose a category")
        if self.published and (self.weight_grams is None or self.weight_grams <= 0):
            raise ValueError("Product weight in grams must be greater than 0")
        if (
            self.max_order_quantity is not None
            and self.max_order_quantity < self.min_order_quantity
        ):
            raise ValueError("Maximum order quantity must be at least the minimum")
        validate_dropship_suggested_bounds(
            dropship_price=self.dropship_price,
            dropship_suggested_price=self.dropship_suggested_price,
            min_sell_price=self.min_sell_price,
            max_sell_price=self.max_sell_price,
        )
        return self


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    title: str | None = None
    subtitle: str | None = None
    category_id: uuid.UUID | None = None
    category: str | None = Field(default=None, max_length=80)
    # Omitted = keep. Null clears it.
    supplier_id: uuid.UUID | None = None
    price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    compare_at_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    # Omitted = keep. Null clears it.
    cost_price: CostPrice | None = None
    regular_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    base_discount_percent: Percent | None = None
    tier_mode: Literal["global", "custom"] | None = None
    tiers: list[QuantityTier] | None = Field(default=None, max_length=MAX_TIERS)
    quantity: int | None = Field(default=None, ge=0, le=MAX_QUANTITY)
    weight_grams: int | None = Field(default=None, ge=0, le=500_000)
    allow_dropshipping: bool | None = None
    dropship_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    dropship_suggested_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    dropship_notes: str | None = Field(default=None, max_length=500)
    min_sell_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    max_sell_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    status: StockStatus | None = None
    badge: ProductBadge | None = None
    # Omitted = keep the product's badges. [] = remove them all.
    badge_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_PER_PRODUCT)
    image_src: str | None = None
    featured: bool | None = None
    published: bool | None = None
    # A new slug. The old one keeps resolving to this product (see product_slug_redirects).
    slug: str | None = None
    sku: str | None = Field(default=None, max_length=64)
    seo_title: str | None = None
    seo_description: str | None = None
    seo_keywords: str | None = None
    content: ProductContent | None = None
    min_order_quantity: int | None = Field(default=None, ge=1, le=QUANTITY_CEILING)
    max_order_quantity: int | None = Field(default=None, ge=1, le=QUANTITY_CEILING)
    # Omitted = leave variants as they are. [] = remove them all (price and stock go back
    # to the product row).
    variants: list[VariantInput] | None = Field(default=None, max_length=MAX_VARIANTS)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = clean_line(value, 200)
        if not text:
            raise ValueError("Product name is required")
        return text

    @field_validator("subtitle")
    @classmethod
    def _subtitle(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return clean_line(value, 300)

    @field_validator("image_src")
    @classmethod
    def _image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return clean_media_ref(value)

    @field_validator("category")
    @classmethod
    def _category(cls, value: str | None) -> str | None:
        return _category_slug(value)

    @field_validator("tiers")
    @classmethod
    def _tiers(cls, value: list[QuantityTier] | None) -> list[QuantityTier] | None:
        return None if value is None else clean_tiers(value)

    @field_validator("slug")
    @classmethod
    def _slug(cls, value: str | None) -> str | None:
        return None if value is None else clean_slug(value)

    @field_validator("sku")
    @classmethod
    def _sku(cls, value: str | None) -> str | None:
        return clean_product_sku(value)

    @field_validator("dropship_notes")
    @classmethod
    def _dropship_notes(cls, value: str | None) -> str | None:
        return clean_dropship_notes(value)

    @field_validator("seo_title")
    @classmethod
    def _seo_title(cls, value: str | None) -> str | None:
        return None if value is None else clean_line(value, SEO_TITLE_MAX)

    @field_validator("seo_description")
    @classmethod
    def _seo_description(cls, value: str | None) -> str | None:
        return None if value is None else clean_line(value, SEO_DESCRIPTION_MAX)

    @field_validator("seo_keywords")
    @classmethod
    def _seo_keywords(cls, value: str | None) -> str | None:
        return None if value is None else clean_keywords(value)


class AdminProductCard(BaseModel):
    id: uuid.UUID
    slug: str
    sku: str | None = None
    title: str
    subtitle: str
    # `category` is the top-level ancestor's slug (the legacy gadgets/fashion value);
    # `category_*` describe the node the product is assigned to.
    category: str
    # None only for a draft saved before a category was chosen.
    category_id: uuid.UUID | None
    category_slug: str
    category_name: str
    category_path: list[CategoryRef]
    supplier_id: uuid.UUID | None = None
    supplier_name: str | None = None
    supplier: SupplierRef | None = None
    price: int
    compare_at_price: int | None
    cost_price: CostPrice | None = None
    quantity: int | None
    weight_grams: int | None = None
    allow_dropshipping: bool = False
    dropship_price: int | None = None
    dropship_suggested_price: int | None = None
    dropship_notes: str | None = None
    min_sell_price: int | None = None
    max_sell_price: int | None = None
    status: StockStatus
    badge: ProductBadge | None
    # Every badge on the product, in display order, including switched-off ones.
    badges: list[BadgeRef] = Field(default_factory=list)
    image_src: str
    featured: bool
    published: bool
    has_variants: bool = False
    created_at: datetime


class AdminProductRead(AdminProductCard):
    content: ProductContent
    # The regular price, the base % (saved, or derived from price/compare_at_price) and the
    # quantity tier choice. `tiers` is the product's own list (used when tier_mode is custom).
    regular_price: int = 0
    base_discount_percent: Percent = Decimal("0.00")
    tier_mode: Literal["global", "custom"] = "global"
    tiers: list[QuantityTier] = Field(default_factory=list)
    min_order_quantity: int = 1
    max_order_quantity: int | None = None
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    variants: list[VariantRead] = Field(default_factory=list)
    updated_at: datetime


class AdminProductMetrics(BaseModel):
    """Summary cards. Scoped to the category tab only."""

    total: int
    live: int
    hidden: int
    sold_out: int


class CategoryCounts(BaseModel):
    all: int
    gadgets: int
    fashion: int


MAX_BULK_DELETE = 100


class ProductBulkDelete(BaseModel):
    """Raw ids; the endpoint checks them so each problem gets a clear message."""

    model_config = ConfigDict(extra="forbid")

    ids: list[object]


class BulkDeleteIssue(BaseModel):
    id: uuid.UUID
    reason: Literal["not_found", "error"]
    message: str


class ProductBulkDeleteResult(BaseModel):
    """Each product is deleted on its own: one problem does not undo the others."""

    requested: int
    deleted: int
    deleted_ids: list[uuid.UUID]
    skipped: list[BulkDeleteIssue]
    failed: list[BulkDeleteIssue]


class AdminProductList(BaseModel):
    items: list[AdminProductCard]
    total: int
    page: int
    page_size: int
    pages: int
    metrics: AdminProductMetrics
    category_counts: CategoryCounts


class PublicGalleryImage(BaseModel):
    kind: MediaKind = "image"
    src: str
    youtube_id: str = ""
    alt: str
    thumbnail: str = ""


class PublicSpec(BaseModel):
    label: str
    value: str
    group: SpecGroup


class PublicFaq(BaseModel):
    question: str
    answer: str


class PublicOptionValue(BaseModel):
    id: str
    label: str
    swatch: str


class PublicOptionGroup(BaseModel):
    id: str
    name: str
    kind: OptionKind
    values: list[PublicOptionValue]


class PublicProductCard(BaseModel):
    """Storefront card. cost_price, quantity, and published stay off this model."""

    id: uuid.UUID
    slug: str
    sku: str | None = None
    title: str
    subtitle: str
    category: str
    category_id: uuid.UUID
    category_slug: str
    category_name: str
    price: int
    compare_at_price: int | None
    unit_label: str
    image_src: str
    image_alt: str
    badge: ProductBadge | None
    # Active badges only, in display order.
    badges: list[PublicBadge] = Field(default_factory=list)
    status: StockStatus
    featured: bool
    # True when the price shown is the lowest of several variants ("From ...").
    has_variants: bool = False
    weight_grams: int | None = None
    # Last change to the product row (sitemap lastmod).
    updated_at: datetime | None = None


class PublicProductDetail(PublicProductCard):
    category_path: list[CategoryRef]
    # Search snippet overrides; "" = use the title / description.
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    tagline: str
    description: str
    stock_label: str
    gallery: list[PublicGalleryImage]
    highlights: list[str]
    suitable_for: list[str]
    package_items: list[str]
    how_to_use: list[str]
    story_heading: str
    story_body: str
    story_bullets: list[str]
    quality_title: str
    quality_body: str
    quality_image_src: str
    quality_image_alt: str
    specs: list[PublicSpec]
    faqs: list[PublicFaq]
    options: list[PublicOptionGroup]
    variants: list[PublicVariant] = Field(default_factory=list)
    min_per_order: int = 1
    # min(order limit, stock) for a plain product; the order limit for one with variants
    # (each variant has its own `max_quantity`).
    max_per_order: int = DEFAULT_MAX_QUANTITY
    # Regular price, base % and the quantity tiers in force, so the page can show the price
    # for any quantity. Display only: the cart and checkout price on the server.
    pricing: ProductPricing | None = None
    related: list[PublicProductCard]


class PublicCategoryCounts(BaseModel):
    gadgets: int
    fashion: int


class AvailabilityCounts(BaseModel):
    available: int
    sold_out: int
    coming_soon: int


class PublicProductList(BaseModel):
    items: list[PublicProductCard]
    total: int
    page: int
    page_size: int
    pages: int
    category_counts: PublicCategoryCounts
    availability_counts: AvailabilityCounts


class AdminProductQuery(BaseModel):
    q: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=80)
    category_id: uuid.UUID | None = None
    supplier_id: uuid.UUID | None = None
    include_descendants: bool = True
    status: StockStatus | None = None
    visibility: Visibility | None = None
    min_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    max_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    missing_weight: bool | None = None
    sort: AdminSort = "catalog"
    page: int = Field(1, ge=1, le=10_000)
    page_size: int = Field(10, ge=1, le=100)

    @field_validator("q")
    @classmethod
    def _q(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = " ".join(value.split())
        return text or None

    @model_validator(mode="after")
    def _price_range(self) -> Self:
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError("min_price cannot be greater than max_price")
        return self

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


class CatalogQuery(BaseModel):
    # Any category slug (or id). Products of its subcategories are included by default.
    category: str | None = Field(default=None, max_length=80)
    category_id: uuid.UUID | None = None
    include_descendants: bool = True
    status: str | None = Field(default=None, max_length=80)
    badge: ProductBadge | None = None
    view: CatalogView | None = None
    # Free-text search over title, subtitle, slug and category name (every word must match).
    q: str | None = Field(default=None, max_length=100)
    min_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    max_price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    sort: CatalogSort = "popularity"
    page: int = Field(1, ge=1, le=10_000)
    page_size: int = Field(8, ge=1, le=48)

    @field_validator("status")
    @classmethod
    def _status(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        allowed = {item.value for item in StockStatus}
        parts: list[str] = []
        for raw in value.split(","):
            item = raw.strip()
            if not item:
                continue
            if item not in allowed:
                raise ValueError("status must be available, sold-out, or coming-soon")
            if item not in parts:
                parts.append(item)
        return ",".join(parts) or None

    @model_validator(mode="after")
    def _price_range(self) -> Self:
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError("min_price cannot be greater than max_price")
        return self

    @property
    def statuses(self) -> list[str]:
        if not self.status:
            return []
        return self.status.split(",")

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size
