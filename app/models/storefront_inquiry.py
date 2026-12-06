"""Phase 12: Storefront contact form inquiry model."""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Index, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class StorefrontContactInquiry(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Customer message submitted from a partner store's /contact page."""

    __tablename__ = "storefront_contact_inquiries"
    __table_args__ = (
        Index("ix_storefront_contact_inquiries_store_id", "store_id"),
        Index("ix_storefront_contact_inquiries_dropshipper_id", "dropshipper_id"),
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_stores.id", ondelete="CASCADE"), nullable=False
    )
    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    sender_name: Mapped[str] = mapped_column(String(120), nullable=False)
    sender_phone: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=""
    )
    sender_email: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default=""
    )
    message: Mapped[str] = mapped_column(String(1500), nullable=False)
    is_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
