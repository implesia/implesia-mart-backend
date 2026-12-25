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


class SubscriptionPeriodMethod(StrEnum):
    WALLET = "wallet"
    BKASH = "bkash"
    NAGAD = "nagad"
    BANK = "bank"
    ADMIN_GRANT = "admin_grant"
    LAUNCH_FREE = "launch_free"


class SubscriptionPeriodStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    SUPERSEDED = "superseded"


class AccountEventActorType(StrEnum):
    PARTNER = "partner"
    ADMIN = "admin"
    SYSTEM = "system"


class AccountEventType(StrEnum):
    APPLICATION_SUBMITTED = "application_submitted"
    APPLICATION_APPROVED = "application_approved"
    APPLICATION_REJECTED = "application_rejected"
    ACCOUNT_SUSPENDED = "account_suspended"
    ACCOUNT_REACTIVATED = "account_reactivated"
    STORE_PUBLISHED = "store_published"
    STORE_UNPUBLISHED = "store_unpublished"
    PLAN_PURCHASED = "plan_purchased"
    PLAN_RENEWED = "plan_renewed"
    PLAN_AUTO_RENEWED = "plan_auto_renewed"
    PLAN_CHANGED = "plan_changed"
    PLAN_GRANTED = "plan_granted"
    PLAN_CANCELLED = "plan_cancelled"
    PLAN_PAYMENT_SUBMITTED = "plan_payment_submitted"
    PLAN_PAYMENT_APPROVED = "plan_payment_approved"
    PLAN_PAYMENT_REJECTED = "plan_payment_rejected"
    GRACE_STARTED = "grace_started"
    EXPIRED = "expired"
    DOWNGRADED = "downgraded"
    ORDER_HOLD_STARTED = "order_hold_started"
    ORDER_HOLD_RELEASED = "order_hold_released"
    PAYOUT_REQUESTED = "payout_requested"
    PAYOUT_PAID = "payout_paid"
    PAYOUT_REJECTED = "payout_rejected"
    TOPUP_SUBMITTED = "topup_submitted"
    TOPUP_APPROVED = "topup_approved"
    TOPUP_REJECTED = "topup_rejected"
    PAYOUT_ACCOUNT_CHANGE_REQUESTED = "payout_account_change_requested"
    PAYOUT_ACCOUNT_CHANGE_APPROVED = "payout_account_change_approved"
    PAYOUT_ACCOUNT_CHANGE_REJECTED = "payout_account_change_rejected"
    WALLET_ADJUSTED = "wallet_adjusted"
    WARNING_SENT = "warning_sent"
    AUTO_FORWARD_SWITCHED = "auto_forward_switched"
    AUTO_FORWARD_LOCKED = "auto_forward_locked"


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
    name_bn: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    min_withdrawal_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )
    description_bn: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )
    monthly_price: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    yearly_price: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    monthly_price_tbd: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    yearly_price_tbd: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    max_external_products: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_monthly_offline_orders: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # NULL means unlimited. Do not set a Python default: SQLAlchemy treats an
    # explicit None as "missing" when default=1 is set, which capped paid plans
    # at one template. Starter is stored as 1; Growth as 3; Business stays NULL.
    max_templates: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allow_landing_funnel: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # NULL means unlimited. Starter = 0 (disabled), Growth = 5, Business = NULL.
    max_landing_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allow_incomplete_recovery: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_capi_and_gtm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_ad_profit_analytics: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_custom_domain: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_own_courier_api: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    allow_priority_support: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    hide_powered_by: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Phase 6 storefront builder limits (defaults preserve current behaviour)
    max_custom_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    allow_multi_page_templates: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    max_sections_per_page: Mapped[int] = mapped_column(
        Integer, nullable=False, default=12, server_default="12"
    )
    max_published_versions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10, server_default="10"
    )
    allow_marketing_kit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    is_public: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    highlight_badge: Mapped[str | None] = mapped_column(String(60), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    is_price_tbd: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class DropshipperSubscription(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Per-partner active SaaS subscription with auto-renew, 7/3/1-day warnings & grace."""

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
    trx_id_normalized: Mapped[str | None] = mapped_column(String(120), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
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


class DropshipperSubscriptionPeriod(UUIDPrimaryKeyMixin, Base):
    """Append-only record of every purchased, renewed, auto-renewed, or admin-granted period."""

    __tablename__ = "dropshipper_subscription_periods"
    __table_args__ = (
        CheckConstraint(
            "billing_cycle IN ('monthly', 'yearly')", name="period_billing_cycle_known"
        ),
        CheckConstraint("amount >= 0", name="period_amount_non_negative"),
        Index(
            "ix_dropshipper_sub_periods_dropshipper_created",
            "dropshipper_id",
            "created_at",
        ),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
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
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    payment_method: Mapped[str] = mapped_column(String(32), nullable=False)
    payment_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=SubscriptionPeriodStatus.ACTIVE.value,
        server_default=SubscriptionPeriodStatus.ACTIVE.value,
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    plan: Mapped[DropshipperPlan] = relationship(foreign_keys=[plan_id])


class DropshipperAccountEvent(UUIDPrimaryKeyMixin, Base):
    """Append-only auditable timeline of account, subscription, and money events per partner."""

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
        String(16),
        nullable=False,
        default=AccountEventActorType.SYSTEM.value,
        server_default=AccountEventActorType.SYSTEM.value,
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

    plan: Mapped[DropshipperPlan | None] = relationship(foreign_keys=[plan_id])
