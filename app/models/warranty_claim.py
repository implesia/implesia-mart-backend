"""Phase 9 (F4) warranty claim model."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class WarrantyClaimStatus(StrEnum):
    PENDING = "pending"
    INFO_REQUESTED = "info_requested"
    APPROVED_REPLACE = "approved_replace"
    APPROVED_REPAIR = "approved_repair"
    REJECTED = "rejected"
    COMPLETED = "completed"


class WarrantyClaim(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Customer/partner warranty claim handled by Implesia admin (no auto-refunds)."""

    __tablename__ = "warranty_claims"
    __table_args__ = (
        Index("ix_warranty_claims_order_id", "order_id"),
        Index("ix_warranty_claims_order_item_id", "order_item_id"),
        Index("ix_warranty_claims_product_id", "product_id"),
        Index("ix_warranty_claims_dropshipper_id", "dropshipper_id"),
        Index("ix_warranty_claims_status", "status"),
        Index("ix_warranty_claims_reviewed_by", "reviewed_by"),
    )

    claim_number: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False
    )
    order_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("order_items.id", ondelete="SET NULL"), nullable=True
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    dropshipper_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    description: Mapped[str] = mapped_column(String(1000), nullable=False)
    proof_keys_json: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=list,
        server_default="[]",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=WarrantyClaimStatus.PENDING.value,
        server_default=WarrantyClaimStatus.PENDING.value,
    )
    partner_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    partner_forwarded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    admin_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    rejection_reason: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    warranty_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
