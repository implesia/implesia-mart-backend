"""Phase 38 schemas: external products, offline orders, incomplete checkout, ad spend & 360°."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# External Products
# ---------------------------------------------------------------------------
import re
import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.product import clean_line, clean_media_ref

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def strip_html_tags(raw: str, max_len: int = 8000) -> str:
    """Strip HTML tags to plain text (A-21)."""
    if not raw:
        return ""
    return _HTML_TAG_RE.sub("", raw).strip()[:max_len]


class ExternalProductVariantSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=60)
    values: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = strip_html_tags(clean_line(value, 60), 60)
        if not cleaned:
            raise ValueError("Variant name cannot be empty")
        return cleaned

    @field_validator("values")
    @classmethod
    def _clean_values(cls, items: list[str]) -> list[str]:
        out: list[str] = []
        for item in items:
            cleaned = strip_html_tags(clean_line(str(item), 40), 40)
            if cleaned:
                out.append(cleaned)
        return out


def sanitize_external_variants_for_read(raw: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Read-time sanitizer for legacy variants_json rows (never mutates DB)."""
    if not raw or not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:50]:
        if not isinstance(item, dict):
            continue
        name = strip_html_tags(clean_line(str(item.get("name") or ""), 60), 60)
        vals_raw = item.get("values")
        vals: list[str] = []
        if isinstance(vals_raw, list):
            for v in vals_raw[:20]:
                cv = strip_html_tags(clean_line(str(v), 40), 40)
                if cv:
                    vals.append(cv)
        if name:
            out.append({"name": name, "values": vals})
    return out


class ExternalProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=200)
    slug: str | None = Field(default=None, max_length=220)
    description: str = Field(default="", max_length=8000)
    price: int = Field(ge=1, le=10_000_000)
    compare_at_price: int | None = Field(default=None, ge=0, le=10_000_000)
    cost_price: int | None = Field(default=None, ge=0, le=10_000_000)
    stock: int = Field(default=0, ge=0, le=1_000_000)
    weight_grams: int = Field(default=500, ge=0, le=100_000)
    sku: str = Field(default="", max_length=64)
    image_urls: list[str] = Field(default_factory=list, max_length=12)
    variants_json: list[ExternalProductVariantSchema] = Field(default_factory=list, max_length=50)
    is_featured: bool = False
    is_active: bool = True

    @field_validator("title", "sku")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        return clean_line(value, 200)

    @field_validator("description")
    @classmethod
    def _clean_desc(cls, value: str) -> str:
        return strip_html_tags(value, 8000)

    @field_validator("image_urls")
    @classmethod
    def _clean_images(cls, urls: list[str]) -> list[str]:
        return [clean_media_ref(u) for u in urls if u and u.strip()]


class ExternalProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=2, max_length=200)
    slug: str | None = Field(default=None, max_length=220)
    description: str | None = Field(default=None, max_length=8000)
    price: int | None = Field(default=None, ge=1, le=10_000_000)
    compare_at_price: int | None = Field(default=None, ge=0, le=10_000_000)
    cost_price: int | None = Field(default=None, ge=0, le=10_000_000)
    stock: int | None = Field(default=None, ge=0, le=1_000_000)
    weight_grams: int | None = Field(default=None, ge=0, le=100_000)
    sku: str | None = Field(default=None, max_length=64)
    image_urls: list[str] | None = Field(default=None, max_length=12)
    variants_json: list[ExternalProductVariantSchema] | None = Field(default=None, max_length=50)
    is_featured: bool | None = None
    is_active: bool | None = None

    @field_validator("description")
    @classmethod
    def _clean_desc(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return strip_html_tags(value, 8000)

    @field_validator("image_urls")
    @classmethod
    def _clean_images(cls, urls: list[str] | None) -> list[str] | None:
        if urls is None:
            return None
        return [clean_media_ref(u) for u in urls if u and u.strip()]


class ExternalProductRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    store_id: uuid.UUID
    title: str
    slug: str
    description: str
    price: int
    compare_at_price: int | None
    cost_price: int | None
    stock: int
    weight_grams: int
    sku: str
    image_urls: list[str]
    variants_json: list[dict[str, Any]]
    is_featured: bool
    is_active: bool
    hidden_over_plan_limit: bool = False
    created_at: datetime
    updated_at: datetime


class ExternalProductListResponse(BaseModel):
    items: list[ExternalProductRead]
    total: int
    page: int = 1
    limit: int = 100


class ExternalProductImageUploadResponse(BaseModel):
    url: str


# ---------------------------------------------------------------------------
# Offline Orders & Self-Fulfillment
# ---------------------------------------------------------------------------


class DropshipOfflineOrderItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: Literal["implesia", "external"] = "implesia"
    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    quantity: int = Field(ge=1, le=100)
    selling_price: int | None = Field(default=None, ge=1, le=10_000_000)


class DropshipOfflineOrderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[DropshipOfflineOrderItemInput] = Field(min_length=1, max_length=20)
    customer_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=6, max_length=32)
    district: str = Field(default="Dhaka", min_length=2, max_length=80)
    area: str = Field(default="", max_length=120)
    address: str = Field(min_length=4, max_length=400)
    delivery_zone: Literal["inside", "suburban", "outside"] | None = None
    shipping_override: int | None = Field(default=None, ge=0, le=50_000)
    note: str = Field(default="", max_length=500)
    send_to_implesia_now: bool = True
    incomplete_order_id: uuid.UUID | None = None

    @field_validator("customer_name", "phone", "district", "area", "address", "note")
    @classmethod
    def _clean_fields(cls, value: str) -> str:
        return clean_line(value, 500)


class DropshipSelfOrderStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "new",
        "confirmed",
        "packed",
        "shipped",
        "delivered",
        "cancelled",
        "returned",
    ]
    note: str = Field(default="", max_length=300)


# ---------------------------------------------------------------------------
# Incomplete Checkout Recovery
# ---------------------------------------------------------------------------


class PublicIncompleteCheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_name: str = Field(default="", max_length=160)
    phone: str = Field(min_length=6, max_length=24)
    district: str = Field(default="", max_length=80)
    area: str = Field(default="", max_length=120)
    address: str = Field(default="", max_length=500)
    items: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    estimated_total: int = Field(default=0, ge=0, le=100_000_000)
    source_path: str = Field(default="", max_length=200)

    @field_validator("customer_name", "phone", "district", "area", "address", "source_path")
    @classmethod
    def _clean(cls, value: str) -> str:
        return clean_line(value, 500)


class PublicIncompleteCheckoutResponse(BaseModel):
    id: uuid.UUID
    status: str


class DropshipperIncompleteOrderRead(BaseModel):
    id: uuid.UUID
    store_id: uuid.UUID
    customer_name: str
    phone: str
    district: str
    area: str
    address: str
    items_json: list[dict[str, Any]]
    estimated_total: int
    source_path: str
    status: str
    converted_order_number: str | None
    created_at: datetime
    updated_at: datetime


class DropshipperIncompleteOrderListResponse(BaseModel):
    items: list[DropshipperIncompleteOrderRead]
    total: int


class DropshipperIncompleteOrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["open", "contacted", "converted", "dismissed"]


# ---------------------------------------------------------------------------
# Ad Spend & True Net Profit Analytics
# ---------------------------------------------------------------------------


class AdSpendCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spend_date: date
    platform: Literal["meta", "tiktok", "google", "other"] = "meta"
    amount_bdt: int = Field(ge=0, le=100_000_000)
    note: str = Field(default="", max_length=250)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str) -> str:
        return clean_line(value, 250)


class AdSpendRead(BaseModel):
    id: uuid.UUID
    spend_date: date
    platform: str
    amount_bdt: int
    note: str
    created_at: datetime


class AdSpendListResponse(BaseModel):
    items: list[AdSpendRead]
    total_amount_bdt: int


class DropshipperAnalyticsOverview(BaseModel):
    gross_profit_bdt: int
    rto_deductions_bdt: int
    ad_spend_bdt: int
    net_profit_bdt: int
    total_orders: int
    implesia_orders_count: int
    external_orders_count: int
    delivered_count: int
    returned_count: int
    pending_partner_count: int
    incomplete_open_count: int
    incomplete_converted_count: int


# ---------------------------------------------------------------------------
# Admin 360° Partner Overview
# ---------------------------------------------------------------------------


class AdminPartnerTopProduct(BaseModel):
    title: str
    quantity: int
    revenue_bdt: int


class AdminPartner360Overview(BaseModel):
    profile_id: uuid.UUID
    user_id: uuid.UUID
    shop_name: str
    shop_slug: str
    status: str
    tier: str
    auto_forward_orders: bool
    store_slug: str | None
    store_url: str | None
    store_published: bool
    store_published_at: datetime | None = None
    implesia_orders_count: int
    external_orders_count: int
    wholesale_revenue_generated_bdt: int
    partner_profit_total_bdt: int
    delivered_count: int
    returned_count: int
    rto_rate_percent: float
    pending_balance: int
    available_balance: int
    locked_withdrawal_balance: int
    total_earned: int
    total_withdrawn: int
    top_products: list[AdminPartnerTopProduct]
