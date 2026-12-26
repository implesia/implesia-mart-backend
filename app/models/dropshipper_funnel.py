"""Models for Dropshipper Funnels (single-product landing pages) and Storefront Lead Capture."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class DropshipperFunnel(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Partner-managed single-product COD landing funnel."""

    __tablename__ = "dropshipper_funnels"
    __table_args__ = (
        UniqueConstraint("store_id", "slug", name="uq_dropshipper_funnels_store_slug"),
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_stores.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft", index=True)
    product_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    product_source_type: Mapped[str] = mapped_column(String(16), nullable=False, default="implesia")
    config_json: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
        default=dict,
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StorefrontNewsletterSubscriber(UUIDPrimaryKeyMixin, Base):
    """Email/phone lead captured via a partner storefront Newsletter / Lead-Capture section."""

    __tablename__ = "storefront_newsletter_subscribers"

    store_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_stores.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_page: Mapped[str] = mapped_column(String(120), nullable=False, default="/")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
