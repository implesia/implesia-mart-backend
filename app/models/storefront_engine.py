"""Template-driven storefront engine models: StoreTemplate, StoreVersion, StorePage (Phase 6)."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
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


class StoreTemplateTier(StrEnum):
    FREE = "free"
    BUSINESS = "business"


class StoreVersionStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class StorePageType(StrEnum):
    HOME = "home"
    PRODUCTS = "products"
    ABOUT = "about"
    CONTACT = "contact"
    POLICY = "policy"
    CUSTOM = "custom"


class StoreTemplate(TimestampMixin, Base):
    """Display metadata and entitlement tier for storefront templates."""

    __tablename__ = "store_templates"
    __table_args__ = (
        CheckConstraint("tier IN ('free', 'business')", name="store_templates_tier_valid"),
        Index("ix_store_templates_active_sort", "is_active", "sort_order"),
    )

    key: Mapped[str] = mapped_column(String(48), primary_key=True)
    name_bn: Mapped[str] = mapped_column(String(120), nullable=False)
    name_en: Mapped[str] = mapped_column(String(120), nullable=False)
    description_bn: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )
    description_en: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )
    preview_image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    tier: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=StoreTemplateTier.FREE.value,
        server_default=StoreTemplateTier.FREE.value,
    )
    is_multi_page: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class StoreVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned draft/published/archived snapshot of a partner storefront."""

    __tablename__ = "store_versions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'published', 'archived')",
            name="store_versions_status_valid",
        ),
        CheckConstraint("version_number >= 1", name="store_versions_number_positive"),
        UniqueConstraint("store_id", "version_number", name="uq_store_versions_store_number"),
        Index("ix_store_versions_store_status", "store_id", "status"),
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_stores.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=StoreVersionStatus.DRAFT.value,
        server_default=StoreVersionStatus.DRAFT.value,
    )
    version_number: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    template_key: Mapped[str] = mapped_column(
        String(48), nullable=False, default="modern_tech", server_default="modern_tech"
    )
    style_tokens: Mapped[dict[str, Any]] = mapped_column(_json_col(), nullable=False, default=dict)
    header_config: Mapped[dict[str, Any]] = mapped_column(_json_col(), nullable=False, default=dict)
    footer_config: Mapped[dict[str, Any]] = mapped_column(_json_col(), nullable=False, default=dict)
    menus_config: Mapped[dict[str, Any]] = mapped_column(_json_col(), nullable=False, default=dict)
    note: Mapped[str] = mapped_column(String(240), nullable=False, default="", server_default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StorePage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Individual page belonging to a StoreVersion with ordered validated sections."""

    __tablename__ = "store_pages"
    __table_args__ = (
        CheckConstraint(
            "page_type IN ('home', 'products', 'about', 'contact', 'policy', 'custom')",
            name="store_pages_type_valid",
        ),
        UniqueConstraint("version_id", "page_key", name="uq_store_pages_version_key"),
        UniqueConstraint("version_id", "path", name="uq_store_pages_version_path"),
        Index("ix_store_pages_version_order", "version_id", "sort_order"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("store_versions.id", ondelete="CASCADE"), nullable=False
    )
    page_key: Mapped[str] = mapped_column(String(64), nullable=False)
    page_type: Mapped[str] = mapped_column(String(24), nullable=False)
    path: Mapped[str] = mapped_column(String(160), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    seo_config: Mapped[dict[str, Any]] = mapped_column(_json_col(), nullable=False, default=dict)
    sections: Mapped[list[dict[str, Any]]] = mapped_column(
        _json_col(), nullable=False, default=list
    )
