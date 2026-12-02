"""Phase 39 dynamic dropshipping SaaS subscription plans, active subscriptions & manual payments."""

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
    func,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class BillingCycle(StrEnum):
    MONTHLY = "monthly"
    YEARLY = "yearly"


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    GRACE = "grace"
    EXPIRED = "expired"


class PlanPaymentStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class DropshipperPlan(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Admin-editable SaaS subscription tier (starter / growth / business)."""

    __tablename__ = "dropshipper_plans"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_dropshipper_plans_slug"),
        CheckConstraint(
            "monthly_price >= 0 AND yearly_price >= 0",
            name="prices_non_negative",
        ),
    )

    slug: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )
    monthly_price: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    yearly_price: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_external_products: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_monthly_offline_orders: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allow_landing_funnel: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_incomplete_recovery: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_capi_and_gtm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_custom_domain: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_own_courier_api: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    hide_powered_by: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class DropshipperSubscription(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Per-partner active SaaS subscription with auto-renew, 7/3/1-day warnings & 3-day grace."""

    __tablename__ = "dropshipper_subscriptions"
    __table_args__ = (
        UniqueConstraint("dropshipper_id", name="uq_dropshipper_subscriptions_dropshipper_id"),
        CheckConstraint("billing_cycle IN ('monthly', 'yearly')", name="billing_cycle_known"),
        CheckConstraint("status IN ('active', 'grace', 'expired')", name="status_known"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_plans.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    billing_cycle: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=BillingCycle.MONTHLY.value,
        server_default=BillingCycle.MONTHLY.value,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=SubscriptionStatus.ACTIVE.value,
        server_default=SubscriptionStatus.ACTIVE.value,
    )
    auto_renew: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    current_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    grace_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    warned_7d_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    warned_3d_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    warned_1d_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    warned_expired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    warned_grace_last_day_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    order_hold_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    order_hold_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    order_hold_notified_admin_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    plan: Mapped[DropshipperPlan] = relationship(foreign_keys=[plan_id])


class DropshipperPlanPaymentRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Manual bKash / Bangla QR subscription payment submitted by a dropshipper for admin review."""

    __tablename__ = "dropshipper_plan_payment_requests"
    __table_args__ = (
        CheckConstraint("billing_cycle IN ('monthly', 'yearly')", name="billing_cycle_known"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="status_known"),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        Index("ix_dropshipper_plan_payment_requests_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_plan_payment_requests_status", "status"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_plans.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    billing_cycle: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=BillingCycle.MONTHLY.value,
        server_default=BillingCycle.MONTHLY.value,
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_method: Mapped[str] = mapped_column(
        String(32), nullable=False, default="bkash", server_default="bkash"
    )
    sender_number: Mapped[str] = mapped_column(String(32), nullable=False)
    transaction_id: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=PlanPaymentStatus.PENDING.value,
        server_default=PlanPaymentStatus.PENDING.value,
    )
    admin_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    processed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    plan: Mapped[DropshipperPlan] = relationship(foreign_keys=[plan_id])


class DropshipperAccountEvent(UUIDPrimaryKeyMixin, Base):
    """Append-only auditable timeline of account, subscription, and hold events per partner."""

    __tablename__ = "dropshipper_account_events"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('partner', 'admin', 'system')",
            name="account_event_actor_type_known",
        ),
        Index(
            "ix_dropshipper_account_events_dropshipper_occurred",
            "dropshipper_id",
            "occurred_at",
        ),
        Index("ix_dropshipper_account_events_event_type", "event_type"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="system", server_default="system"
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("dropshipper_plans.id", ondelete="SET NULL"), nullable=True, index=True
    )
    amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=dict,
    )
