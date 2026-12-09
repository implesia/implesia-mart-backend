import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.db.base import Base, UUIDPrimaryKeyMixin


class AuditAction(StrEnum):
    PRODUCT_PRICE_UPDATED = "PRODUCT_PRICE_UPDATED"
    PRODUCT_STOCK_UPDATED = "PRODUCT_STOCK_UPDATED"
    PRODUCT_DUPLICATED = "PRODUCT_DUPLICATED"
    PASSWORD_CHANGED = "PASSWORD_CHANGED"
    PASSWORD_RESET_REQUESTED = "PASSWORD_RESET_REQUESTED"
    PASSWORD_RESET_COMPLETED = "PASSWORD_RESET_COMPLETED"
    EMAIL_VERIFIED = "EMAIL_VERIFIED"
    ROLE_CHANGED = "ROLE_CHANGED"
    ROLE_CREATED = "ROLE_CREATED"
    ROLE_UPDATED = "ROLE_UPDATED"
    ROLE_DELETED = "ROLE_DELETED"
    ROLE_PERMISSIONS_UPDATED = "ROLE_PERMISSIONS_UPDATED"
    USER_DISABLED = "USER_DISABLED"
    ORDER_STATUS_CHANGED = "ORDER_STATUS_CHANGED"
    ORDER_DELETED = "ORDER_DELETED"
    BADGE_DELETED = "BADGE_DELETED"
    SUPPLIER_DELETED = "SUPPLIER_DELETED"
    SUPPLIER_MERGED = "SUPPLIER_MERGED"
    COURIER_COD_RECONCILED = "COURIER_COD_RECONCILED"
    DROPSHIPPER_APPROVED = "DROPSHIPPER_APPROVED"
    DROPSHIPPER_REJECTED = "DROPSHIPPER_REJECTED"
    DROPSHIPPER_SUSPENDED = "DROPSHIPPER_SUSPENDED"
    DROPSHIPPER_REACTIVATED = "DROPSHIPPER_REACTIVATED"
    DROPSHIPPING_SETTINGS_UPDATED = "DROPSHIPPING_SETTINGS_UPDATED"
    DROPSHIPPER_PAYOUT_PAID = "DROPSHIPPER_PAYOUT_PAID"
    DROPSHIPPER_PAYOUT_REJECTED = "DROPSHIPPER_PAYOUT_REJECTED"
    DROPSHIPPER_TOPUP_APPROVED = "DROPSHIPPER_TOPUP_APPROVED"
    DROPSHIPPER_TOPUP_REJECTED = "DROPSHIPPER_TOPUP_REJECTED"
    DROPSHIPPER_WALLET_ADJUSTED = "DROPSHIPPER_WALLET_ADJUSTED"
    DROPSHIPPER_STORE_PUBLISHED = "DROPSHIPPER_STORE_PUBLISHED"
    DROPSHIPPER_STORE_UNPUBLISHED = "DROPSHIPPER_STORE_UNPUBLISHED"
    DROPSHIPPER_STORE_SLUG_CHANGED = "DROPSHIPPER_STORE_SLUG_CHANGED"
    DROPSHIPPER_AUTO_FORWARD_LOCKED = "DROPSHIPPER_AUTO_FORWARD_LOCKED"
    DROPSHIPPER_AUTO_FORWARD_UNLOCKED = "DROPSHIPPER_AUTO_FORWARD_UNLOCKED"
    DROPSHIPPER_PLAN_UPDATED = "DROPSHIPPER_PLAN_UPDATED"
    DROPSHIPPER_PLAN_GRANTED = "DROPSHIPPER_PLAN_GRANTED"
    DROPSHIPPER_LAUNCH_MODE_UPDATED = "DROPSHIPPER_LAUNCH_MODE_UPDATED"
    DROPSHIPPER_NID_URLS_VIEWED = "DROPSHIPPER_NID_URLS_VIEWED"
    ORDER_FORWARDED_TO_IMPLESIA = "ORDER_FORWARDED_TO_IMPLESIA"
    ADMIN_WRITE = "ADMIN_WRITE"


class AuditEvent(UUIDPrimaryKeyMixin, Base):
    """One admin change. Rows are inserted with the change and never updated.

    The column is ``metadata``. The attribute is ``event_metadata`` because
    ``metadata`` is already used by the SQLAlchemy base.
    """

    __tablename__ = "audit_events"

    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )
    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=dict,
    )

    def __repr__(self) -> str:
        return f"<AuditEvent {self.action} {self.target_type}:{self.target_id}>"
