import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import conv
from sqlalchemy.types import JSON

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class StockStatus(StrEnum):
    AVAILABLE = "available"
    SOLD_OUT = "sold-out"
    COMING_SOON = "coming-soon"


class ProductBadge(StrEnum):
    NEW = "New"
    BEST_SELLER = "Best Seller"
    LIMITED = "Limited"


class SpecGroup(StrEnum):
    FABRIC = "fabric"
    CONSTRUCTION = "construction"
    SIZING = "sizing"
    CUSTOMIZATION = "customization"
    CARE = "care"
    TIMELINE = "timeline"
    POWER = "power"
    CONNECTIVITY = "connectivity"
    FEATURES = "features"
    BUILD = "build"
    DIMENSIONS = "dimensions"
    WARRANTY = "warranty"
    GENERAL = "general"


class Product(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Storefront catalog row.

    Card columns stay queryable. The long product-page copy lives in `content`
    and is loaded only for detail reads.
    """

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("price >= 0", name="price_non_negative"),
        CheckConstraint(
            "cost_price IS NULL OR cost_price >= 0",
            name="cost_price_non_negative",
        ),
        CheckConstraint(
            "compare_at_price IS NULL OR compare_at_price >= price",
            name="compare_at_gte_price",
        ),
        CheckConstraint("quantity IS NULL OR quantity >= 0", name="quantity_non_negative"),
        CheckConstraint(
            "status IN ('available', 'sold-out', 'coming-soon')",
            name="status_known",
        ),
        CheckConstraint(
            "badge IS NULL OR badge IN ('New', 'Best Seller', 'Limited')",
            name="badge_known",
        ),
        CheckConstraint(
            "min_order_quantity >= 1 AND min_order_quantity <= 1000", name="min_qty_range"
        ),
        CheckConstraint(
            "max_order_quantity IS NULL OR "
            "(max_order_quantity >= min_order_quantity AND max_order_quantity <= 1000)",
            name="max_qty_range",
        ),
        CheckConstraint(
            "base_discount IS NULL OR (base_discount >= 0 AND base_discount <= 9999)",
            name="base_discount_range",
        ),
        CheckConstraint("tier_mode IN ('global', 'custom')", name="tier_mode_known"),
        CheckConstraint(
            "weight_grams IS NULL OR weight_grams >= 0",
            name="weight_grams_non_negative",
        ),
        CheckConstraint(
            "dropship_price IS NULL OR dropship_price >= 0",
            name="dropship_price_non_negative",
        ),
        CheckConstraint(
            "dropship_suggested_price IS NULL OR dropship_suggested_price >= 0",
            name="dropship_suggested_price_non_negative",
        ),
        CheckConstraint(
            "min_sell_price IS NULL OR min_sell_price >= 0",
            name="min_sell_price_non_negative",
        ),
        CheckConstraint(
            "max_sell_price IS NULL OR max_sell_price >= 0",
            name="max_sell_price_non_negative",
        ),
        Index(
            conv("uq_products_sku_lower"),
            text("lower(sku)"),
            unique=True,
            postgresql_where=text("sku IS NOT NULL AND sku <> ''"),
            sqlite_where=text("sku IS NOT NULL AND sku <> ''"),
        ),
        Index(conv("ix_products_storefront"), "published", "category", "status", "price"),
        Index(
            conv("ix_products_category_storefront"), "category_id", "published", "status", "price"
        ),
        Index(conv("ix_products_featured"), "published", "featured"),
        Index(conv("ix_products_sort_order"), "sort_order"),
        Index(conv("ix_products_created_at"), "created_at"),
        Index(conv("ix_products_supplier_id"), "supplier_id"),
        Index(conv("ix_products_allow_dropshipping"), "allow_dropshipping"),
    )

    slug: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    # Optional product-level SKU / Product Code (case-insensitive unique when non-empty).
    sku: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    subtitle: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    # Primary category. Every published product sits in exactly one node of the tree (any
    # level); a draft may have none yet. RESTRICT: a category that still holds products
    # cannot be deleted.
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), nullable=True
    )
    # Optional primary supplier for admin catalog/purchasing. Never returned on public endpoints.
    supplier_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("suppliers.id", ondelete="SET NULL"), nullable=True
    )
    # Deprecated: the pre-0075 enum column. Kept (nullable, no CHECK) for one release so a
    # rollback or a reader of the raw table still works; nothing writes it any more.
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    compare_at_price: Mapped[int | None] = mapped_column(Integer)
    # What the shop paid for the item. Admin product responses only; the storefront never sees it.
    cost_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    # Base discount the admin set, in hundredths of a percent (2800 = 28 %). `price` is then
    # the quantity-1 selling price and `compare_at_price` the regular price. NULL = a price set
    # directly (older rows, variant products): the base % is derived from the two prices.
    base_discount: Mapped[int | None] = mapped_column(Integer)
    # Quantity discounts: "global" follows pricing_settings, "custom" uses `tiers` below
    # ({"min_quantity", "extra"} with `extra` in hundredths of a percent).
    tier_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="global", server_default="global"
    )
    tiers: Mapped[list[Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=list,
        server_default="[]",
    )
    # Null means made to order. Never returned on the public API.
    quantity: Mapped[int | None] = mapped_column(Integer)
    # Exact unit weight in integer grams for courier slab delivery pricing.
    weight_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Dropshipping controls (additive; untouched for retail when False / NULL).
    allow_dropshipping: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    dropship_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dropship_suggested_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dropship_notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    min_sell_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_sell_price: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Phase 9 (F4): Admin-controlled Verified badge & per-product warranty terms.
    is_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    verified_checklist: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    warranty_months: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    warranty_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default="none", server_default="none"
    )
    warranty_covered_bn: Mapped[str] = mapped_column(
        String(1000), nullable=False, default="", server_default=""
    )
    warranty_covered_en: Mapped[str] = mapped_column(
        String(1000), nullable=False, default="", server_default=""
    )
    warranty_excluded_bn: Mapped[str] = mapped_column(
        String(1000), nullable=False, default="", server_default=""
    )
    warranty_excluded_en: Mapped[str] = mapped_column(
        String(1000), nullable=False, default="", server_default=""
    )
    warranty_claim_window_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=7, server_default="7"
    )
    warranty_required_proof: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=lambda: ["photo"],
        server_default='["photo"]',
    )
    warranty_handler: Mapped[str] = mapped_column(
        String(32), nullable=False, default="implesia", server_default="implesia"
    )

    status: Mapped[str] = mapped_column(String(32), nullable=False)
    badge: Mapped[str | None] = mapped_column(String(32))
    image_src: Mapped[str] = mapped_column(
        String(2048), nullable=False, default="", server_default=""
    )
    image_alt: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    unit_label: Mapped[str] = mapped_column(
        String(40), nullable=False, default="", server_default=""
    )
    # Search snippet overrides. Empty = the storefront falls back to the title and a trimmed
    # description. `seo_keywords` is comma-separated.
    seo_title: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    seo_description: Mapped[str] = mapped_column(
        String(320), nullable=False, default="", server_default=""
    )
    seo_keywords: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    # True when the product sells through `product_variants`. Then price, compare_at_price and
    # quantity above are a roll-up of the active variants (see variant_service.rollup), so
    # sorting, filtering and dashboards keep reading one column.
    has_variants: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Per-order limits for this product. Null max = the store-wide limit.
    min_order_quantity: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    max_order_quantity: Mapped[int | None] = mapped_column(Integer)
    featured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    published: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    content: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<Product {self.slug}>"


class ProductSlugRedirect(Base):
    """A slug a product used before. Old links resolve to the product (the storefront 308s)."""

    __tablename__ = "product_slug_redirects"
    __table_args__ = (Index(conv("ix_product_slug_redirects_product_id"), "product_id"),)

    slug: Mapped[str] = mapped_column(String(160), primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )


class ProductVariant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One purchasable combination of a product's option values, with its own price and stock.

    `options` maps option group id to option value id (from `products.content.options`).
    `option_key` is the same mapping as a canonical string so the database itself refuses a
    duplicate combination. Stock `quantity` NULL means made to order.
    """

    __tablename__ = "product_variants"
    __table_args__ = (
        UniqueConstraint("product_id", "option_key", name="uq_product_variants_option_key"),
        CheckConstraint("price >= 0", name="price_non_negative"),
        CheckConstraint(
            "cost_price IS NULL OR cost_price >= 0",
            name="cost_price_non_negative",
        ),
        CheckConstraint(
            "compare_at_price IS NULL OR compare_at_price >= price", name="compare_at_gte_price"
        ),
        CheckConstraint("quantity IS NULL OR quantity >= 0", name="quantity_non_negative"),
        CheckConstraint(
            "weight_grams IS NULL OR weight_grams >= 0",
            name="weight_grams_non_negative",
        ),
        CheckConstraint(
            "dropship_price IS NULL OR dropship_price >= 0",
            name="dropship_price_non_negative",
        ),
        Index(
            conv("uq_product_variants_sku"),
            text("lower(sku)"),
            unique=True,
            postgresql_where=text("sku <> ''"),
            sqlite_where=text("sku <> ''"),
        ),
        Index(conv("ix_product_variants_product"), "product_id", "sort_order"),
    )

    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    options: Mapped[dict[str, str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=False
    )
    option_key: Mapped[str] = mapped_column(String(400), nullable=False)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    compare_at_price: Mapped[int | None] = mapped_column(Integer)
    # Optional per-variant wholesale cost. Admin responses only; never public.
    cost_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    quantity: Mapped[int | None] = mapped_column(Integer)
    # Optional per-variant weight override in integer grams.
    weight_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Optional per-variant wholesale dropshipping price.
    dropship_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    def __repr__(self) -> str:
        return f"<ProductVariant {self.product_id} {self.option_key}>"
