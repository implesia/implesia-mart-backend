"""Phase 6B customer self-service return/replacement request model."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ReturnRequestType(StrEnum):
    RETURN = "return"
    REPLACEMENT = "replacement"


class ReturnRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    COMPLETED = "completed"


class CustomerReturnRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Customer-submitted return or replacement request within the return window."""

    __tablename__ = "customer_return_requests"
    __table_args__ = (
        CheckConstraint(
            "request_type IN ('return', 'replacement')",
            name="ck_customer_return_requests_type_known",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'completed')",
            name="ck_customer_return_requests_status_known",
        ),
        Index("ix_customer_return_requests_order_id", "order_id"),
        Index("ix_customer_return_requests_user_id", "user_id"),
        Index("ix_customer_return_requests_status", "status"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    request_type: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ReturnRequestType.RETURN.value,
        server_default=ReturnRequestType.RETURN.value,
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    photo_keys_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ReturnRequestStatus.PENDING.value,
        server_default=ReturnRequestStatus.PENDING.value,
    )
    admin_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
