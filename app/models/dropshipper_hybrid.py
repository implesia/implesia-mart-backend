"""Phase 38 hybrid dropshipping models: external products, incomplete orders, and ad spend."""

from __future__ import annotations

import uuid
from datetime import date
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


def _json_col() -> Any:
    return JSON().with_variant(JSONB(), "postgresql")


class IncompleteOrderStatus(StrEnum):
    OPEN = "open"
    CONTACTED = "contacted"
    CONVERTED = "converted"
    DISMISSED = "dismissed"


class AdSpendPlatform(StrEnum):
    META = "meta"
    TIKTOK = "tiktok"
    GOOGLE = "google"
    OTHER = "other"


class DropshipperExternalProduct(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Partner's own / externally sourced product listed on their multi-tenant storefront."""

    __tablename__ = "dropshipper_external_products"
    __table_args__ = (
        UniqueConstraint("store_id", "slug", name="uq_dropshipper_external_products_store_slug"),
        CheckConstraint("price >= 0", name="price_non_negative"),
        CheckConstraint(
            "compare_at_price IS NULL OR compare_at_price >= 0",
            name="compare_at_non_negative",
        ),
        CheckConstraint(
            "cost_price IS NULL OR cost_price >= 0",
            name="cost_price_non_negative",
        ),
        CheckConstraint("stock >= 0", name="stock_non_negative"),
        CheckConstraint("weight_grams >= 0", name="weight_non_negative"),
        Index("ix_dropshipper_external_products_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_external_products_store_id", "store_id"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    store_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_stores.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(220), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    compare_at_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    weight_grams: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default="500"
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    image_urls: Mapped[list[str]] = mapped_column(_json_col(), nullable=False, default=list)
    variants_json: Mapped[list[dict[str, Any]]] = mapped_column(
        _json_col(), nullable=False, default=list
    )
    is_featured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )


class DropshipperIncompleteOrder(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Abandoned / incomplete checkout lead captured on a dropshipper's storefront."""

    __tablename__ = "dropshipper_incomplete_orders"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'contacted', 'converted', 'dismissed')",
            name="status_known",
        ),
        CheckConstraint("estimated_total >= 0", name="estimated_total_non_negative"),
        Index("ix_dropshipper_incomplete_orders_store_id", "store_id"),
        Index("ix_dropshipper_incomplete_orders_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_incomplete_orders_phone", "phone"),
        Index("ix_dropshipper_incomplete_orders_store_id_phone", "store_id", "phone"),
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_stores.id", ondelete="CASCADE"), nullable=False
    )
    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    customer_name: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    phone: Mapped[str] = mapped_column(String(24), nullable=False)
    district: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    area: Mapped[str] = mapped_column(String(120), nullable=False, default="", server_default="")
    address: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    items_json: Mapped[list[dict[str, Any]]] = mapped_column(
        _json_col(), nullable=False, default=list
    )
    estimated_total: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    source_path: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default=""
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=IncompleteOrderStatus.OPEN.value,
        server_default=IncompleteOrderStatus.OPEN.value,
    )
    converted_order_number: Mapped[str | None] = mapped_column(String(32), nullable=True)


class DropshipperAdSpend(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Daily ad spend log for true partner net-profit calculation."""

    __tablename__ = "dropshipper_ad_spends"
    __table_args__ = (
        CheckConstraint(
            "platform IN ('meta', 'tiktok', 'google', 'other')",
            name="platform_known",
        ),
        CheckConstraint("amount_bdt >= 0", name="amount_non_negative"),
        Index("ix_dropshipper_ad_spends_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_ad_spends_spend_date", "spend_date"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    spend_date: Mapped[date] = mapped_column(Date, nullable=False)
    platform: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=AdSpendPlatform.META.value,
        server_default=AdSpendPlatform.META.value,
    )
    amount_bdt: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str] = mapped_column(String(250), nullable=False, default="", server_default="")
