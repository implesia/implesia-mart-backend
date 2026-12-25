"""Dropshipping partner profiles, settings, wallet ledger, payouts, and topups."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.user import User


class DropshipperStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUSPENDED = "suspended"


class DropshipperTier(StrEnum):
    NEW = "new"
    TRUSTED = "trusted"
    PRO = "pro"


class PayoutMethod(StrEnum):
    BKASH = "bkash"
    NAGAD = "nagad"
    ROCKET = "rocket"
    BANK = "bank"


class RtoChargeMode(StrEnum):
    ORDER_SHIPPING = "order_shipping"
    FIXED = "fixed"


class WalletEntryType(StrEnum):
    CREDIT_PENDING = "credit_pending"
    UNLOCK_AVAILABLE = "unlock_available"
    DEBIT_RTO = "debit_rto"
    DEBIT_WITHDRAWAL_LOCK = "debit_withdrawal_lock"
    WITHDRAWAL_PAID = "withdrawal_paid"
    WITHDRAWAL_REFUND = "withdrawal_refund"
    CREDIT_TOPUP = "credit_topup"
    ADMIN_ADJUSTMENT = "admin_adjustment"
    SUBSCRIPTION_PAYMENT = "subscription_payment"
    PROFIT_CLAWBACK = "profit_clawback"
    REFERRAL_BONUS = "referral_bonus"


class WalletBucket(StrEnum):
    PENDING = "pending"
    AVAILABLE = "available"
    LOCKED = "locked"


class PayoutRequestStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    REJECTED = "rejected"


class TopupRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class DropshippingSettings(TimestampMixin, Base):
    """Singleton platform-wide dropshipping policy (id = 1)."""

    __tablename__ = "dropshipping_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("registration_fee >= 0", name="registration_fee_non_negative"),
        CheckConstraint(
            "new_seller_max_active_orders >= 0",
            name="new_seller_max_active_orders_non_negative",
        ),
        CheckConstraint(
            "trusted_delivery_threshold >= 0",
            name="trusted_delivery_threshold_non_negative",
        ),
        CheckConstraint("negative_wallet_limit <= 0", name="negative_wallet_limit_non_positive"),
        CheckConstraint("payout_unlock_days >= 0", name="payout_unlock_days_non_negative"),
        CheckConstraint("min_withdrawal_amount >= 0", name="min_withdrawal_amount_non_negative"),
        CheckConstraint(
            "rto_charge_mode IN ('order_shipping', 'fixed')",
            name="rto_charge_mode_known",
        ),
        CheckConstraint("rto_fixed_fee >= 0", name="rto_fixed_fee_non_negative"),
        CheckConstraint(
            "platform_fee_percent >= 0 AND platform_fee_percent <= 100",
            name="platform_fee_percent_range",
        ),
        CheckConstraint("packaging_fee_flat >= 0", name="packaging_fee_flat_non_negative"),
        CheckConstraint(
            "trusted_max_rto_percent >= 0 AND trusted_max_rto_percent <= 100",
            name="trusted_max_rto_percent_range",
        ),
        CheckConstraint(
            "mfs_payout_fee_type IN ('percent', 'flat')",
            name="mfs_payout_fee_type_known",
        ),
        CheckConstraint(
            "mfs_payout_fee_value >= 0",
            name="mfs_payout_fee_value_non_negative",
        ),
        CheckConstraint(
            "bank_payout_fee_flat >= 0",
            name="bank_payout_fee_flat_non_negative",
        ),
        CheckConstraint(
            "referral_min_delivered_orders >= 1",
            name="referral_min_delivered_orders_positive",
        ),
        CheckConstraint(
            "referral_delivery_bonus_referrer >= 0",
            name="referral_delivery_bonus_referrer_non_negative",
        ),
        CheckConstraint(
            "referral_delivery_bonus_referee >= 0",
            name="referral_delivery_bonus_referee_non_negative",
        ),
        CheckConstraint(
            "referral_plan_bonus_monthly_pct >= 0 AND referral_plan_bonus_monthly_pct <= 100",
            name="referral_plan_bonus_monthly_pct_range",
        ),
        CheckConstraint(
            "referral_plan_bonus_yearly_pct >= 0 AND referral_plan_bonus_yearly_pct <= 100",
            name="referral_plan_bonus_yearly_pct_range",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    registration_fee: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    new_seller_max_active_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    trusted_delivery_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    trusted_max_rto_percent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default="30"
    )
    negative_wallet_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=-300, server_default="-300"
    )
    payout_unlock_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    require_cod_reconciled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    min_withdrawal_amount: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default="500"
    )
    rto_charge_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RtoChargeMode.ORDER_SHIPPING.value,
        server_default=RtoChargeMode.ORDER_SHIPPING.value,
    )
    rto_fixed_fee: Mapped[int] = mapped_column(
        Integer, nullable=False, default=130, server_default="130"
    )
    platform_fee_percent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    packaging_fee_flat: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    subscription_grace_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=7, server_default="7"
    )
    subscription_expiry_policy: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="downgrade_to_free",
        server_default="downgrade_to_free",
    )
    expiry_reminder_days: Mapped[str] = mapped_column(
        String(64), nullable=False, default="7,3,1", server_default="7,3,1"
    )
    pending_partner_remind_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=24, server_default="24"
    )
    pending_partner_autocancel_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=48, server_default="48"
    )
    launch_free_mode: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    launch_notice_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=14, server_default="14"
    )
    launch_free_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notify_partners_on_low_stock: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    low_stock_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    default_reorder_lead_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=7, server_default="7"
    )
    onboarding_help_video_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    show_home_dual_strip: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    approval_review_time_bn: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
        default="২৪–৪৮ ঘণ্টার মধ্যে অ্যাডমিন যাচাই",
        server_default="২৪–৪৮ ঘণ্টার মধ্যে অ্যাডমিন যাচাই",
    )
    approval_review_time_en: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
        default="Admin review within 24–48 hours",
        server_default="Admin review within 24–48 hours",
    )
    launch_mode_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    launch_mode_note_bn: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    launch_mode_note_en: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    calc_example_title_bn: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
        default="ওয়্যারলেস ইয়ারবাডস / স্মার্টওয়াচ",
        server_default="ওয়্যারলেস ইয়ারবাডস / স্মার্টওয়াচ",
    )
    calc_example_title_en: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
        default="Wireless Earbuds / Smartwatch",
        server_default="Wireless Earbuds / Smartwatch",
    )
    calc_example_retail_price: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1290, server_default="1290"
    )
    calc_example_profit_min: Mapped[int] = mapped_column(
        Integer, nullable=False, default=220, server_default="220"
    )
    calc_example_profit_max: Mapped[int] = mapped_column(
        Integer, nullable=False, default=350, server_default="350"
    )
    auto_forward_eligible_min_delivered: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    auto_forward_eligible_max_rto_percent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default="20"
    )
    auto_suspend_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    auto_suspend_min_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=15, server_default="15"
    )
    auto_suspend_max_rto_percent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=45, server_default="45"
    )
    new_partner_call_confirm_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    risk_min_finished_parcels: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    risk_high_success_below_pct: Mapped[int] = mapped_column(
        Integer, nullable=False, default=50, server_default="50"
    )
    risk_medium_success_below_pct: Mapped[int] = mapped_column(
        Integer, nullable=False, default=80, server_default="80"
    )
    risk_own_db_rto_high_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2, server_default="2"
    )
    risk_own_db_rto_medium_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    risk_velocity_24h_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    risk_require_advance_on_high: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    risk_cache_retention_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=72, server_default="72"
    )
    payout_weekdays: Mapped[str] = mapped_column(
        String(32), nullable=False, default="mon,thu", server_default="mon,thu"
    )
    payout_cutoff_hour_dhaka: Mapped[int] = mapped_column(
        Integer, nullable=False, default=14, server_default="14"
    )
    payout_holidays: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    payout_account_change_cooldown_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=48, server_default="48"
    )
    dropship_rto_reserve_amount: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default="500"
    )
    mfs_payout_fee_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="percent", server_default="percent"
    )
    mfs_payout_fee_value: Mapped[Decimal] = mapped_column(
        Numeric(6, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    bank_payout_fee_flat: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    referral_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    referral_min_delivered_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    referral_delivery_bonus_referrer: Mapped[int] = mapped_column(
        Integer, nullable=False, default=250, server_default="250"
    )
    referral_delivery_bonus_referee: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )
    referral_plan_bonus_monthly_pct: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default="20"
    )
    referral_plan_bonus_yearly_pct: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10, server_default="10"
    )


class DropshipperProfile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """KYC, shop branding, payout details, and cached wallet counters for a dropshipper."""

    __tablename__ = "dropshipper_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_dropshipper_profiles_user_id"),
        UniqueConstraint("shop_slug", name="uq_dropshipper_profiles_shop_slug"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'suspended')",
            name="status_known",
        ),
        CheckConstraint(
            "tier IN ('new', 'trusted', 'pro')",
            name="tier_known",
        ),
        CheckConstraint(
            "payout_method IN ('bkash', 'nagad', 'rocket', 'bank')",
            name="payout_method_known",
        ),
        CheckConstraint(
            "locked_withdrawal_balance >= 0 AND total_earned >= 0 AND total_withdrawn >= 0 "
            "AND delivered_count >= 0 AND returned_count >= 0",
            name="counters_non_negative",
        ),
        CheckConstraint(
            "nid_check_status IS NULL OR nid_check_status IN ('passed', 'needs_review')",
            name="nid_check_status_known",
        ),
        Index("ix_dropshipper_profiles_status", "status"),
        Index("ix_dropshipper_profiles_shop_slug", "shop_slug"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=DropshipperStatus.PENDING.value,
        server_default=DropshipperStatus.PENDING.value,
    )
    tier: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=DropshipperTier.NEW.value,
        server_default=DropshipperTier.NEW.value,
    )
    shop_slug: Mapped[str] = mapped_column(String(80), nullable=False)
    shop_name: Mapped[str] = mapped_column(String(160), nullable=False)
    shop_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    shop_logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    shop_address: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )
    business_url: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    nid_number: Mapped[str] = mapped_column(
        String(40), nullable=False, default="", server_default=""
    )
    nid_number_normalized: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    nid_front_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    nid_back_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    nid_front_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    nid_back_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Soft browser OCR result. Null means the row predates the check (no backfill).
    nid_check_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    nid_check_details: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    payout_method: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=PayoutMethod.BKASH.value,
        server_default=PayoutMethod.BKASH.value,
    )
    payout_account_number: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=""
    )
    payout_account_name: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    bank_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    bank_branch: Mapped[str | None] = mapped_column(String(120), nullable=True)
    auto_forward_orders: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    notification_preferences: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    payout_account_change_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    rto_alert_last_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_forward_locked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    auto_forward_lock_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    auto_forward_locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    marketing_footer: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    auto_forward_locked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    policy_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    policy_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    warning_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_warning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    referral_code: Mapped[str | None] = mapped_column(String(24), nullable=True, unique=True)
    referred_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    pending_balance: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    available_balance: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    locked_withdrawal_balance: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_earned: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_withdrawn: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    delivered_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    returned_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    resubmitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    onboarding_dismissed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    onboarding_store_shared_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    rto_reserve_override: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = relationship(foreign_keys=[user_id])


class DropshipperWalletTransaction(UUIDPrimaryKeyMixin, Base):
    """Immutable double-entry ledger for dropshipper profit credits, RTO debits, and payouts."""

    __tablename__ = "dropshipper_wallet_transactions"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key", name="uq_dropshipper_wallet_transactions_idempotency_key"
        ),
        CheckConstraint(
            "entry_type IN ('credit_pending', 'unlock_available', 'debit_rto', "
            "'debit_withdrawal_lock', 'withdrawal_paid', 'withdrawal_refund', "
            "'credit_topup', 'admin_adjustment', 'subscription_payment', "
            "'profit_clawback', 'referral_bonus')",
            name="entry_type_known",
        ),
        CheckConstraint(
            "balance_bucket IN ('pending', 'available', 'locked')",
            name="balance_bucket_known",
        ),
        Index("ix_dropshipper_wallet_tx_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_wallet_tx_unlock_at", "unlock_at"),
        Index(
            "ix_dropshipper_wallet_tx_dropshipper_created",
            "dropshipper_id",
            text("created_at DESC"),
        ),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    payout_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    topup_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_bucket: Mapped[str] = mapped_column(String(24), nullable=False)
    running_balance: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unlock_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unlocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    note: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DropshipperPayoutMethod(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Saved payout destination (bKash, Nagad, Rocket, or Bank) for a dropshipper."""

    __tablename__ = "dropshipper_payout_methods"
    __table_args__ = (
        CheckConstraint(
            "method IN ('bkash', 'nagad', 'rocket', 'bank')",
            name="ck_ds_payout_methods_method_known",
        ),
        Index("ix_ds_payout_methods_dropshipper_id", "dropshipper_id"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    method: Mapped[str] = mapped_column(String(24), nullable=False)
    account_name: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    account_number: Mapped[str] = mapped_column(String(64), nullable=False)
    bank_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    branch_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    routing_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    is_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )


class DropshipperPayoutRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Withdrawal request submitted by an approved dropshipper."""

    __tablename__ = "dropshipper_payout_requests"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("payout_fee_amount >= 0", name="payout_fee_non_negative"),
        CheckConstraint("status IN ('pending', 'paid', 'rejected')", name="status_known"),
        CheckConstraint(
            "payout_method IN ('bkash', 'nagad', 'rocket', 'bank')",
            name="payout_method_known",
        ),
        Index("ix_dropshipper_payout_requests_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_payout_requests_status", "status"),
        Index("ix_dropshipper_payout_requests_scheduled_date", "scheduled_payout_date"),
        Index(
            "ix_dropshipper_payout_requests_idempotency_key",
            "dropshipper_id",
            "idempotency_key",
            unique=True,
        ),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    payout_method_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("dropshipper_payout_methods.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    payout_fee_amount: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    net_payout_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=PayoutRequestStatus.PENDING.value,
        server_default=PayoutRequestStatus.PENDING.value,
    )
    payout_method: Mapped[str] = mapped_column(String(24), nullable=False)
    payout_account_number: Mapped[str] = mapped_column(String(64), nullable=False)
    payout_account_name: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    bank_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    bank_branch: Mapped[str | None] = mapped_column(String(120), nullable=True)
    routing_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    admin_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    processed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled_payout_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)


class DropshipperTopupRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Wallet top-up request (e.g. to clear negative RTO balance) submitted by a dropshipper."""

    __tablename__ = "dropshipper_topup_requests"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="status_known"),
        Index("ix_dropshipper_topup_requests_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_topup_requests_status", "status"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(32), nullable=False)
    sender_number: Mapped[str] = mapped_column(String(32), nullable=False)
    transaction_id: Mapped[str] = mapped_column(String(120), nullable=False)
    trx_id_normalized: Mapped[str | None] = mapped_column(String(120), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=TopupRequestStatus.PENDING.value,
        server_default=TopupRequestStatus.PENDING.value,
    )
    admin_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    processed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DropshipperAdminNote(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Internal staff notes on a dropshipper partner (audited, never exposed publicly)."""

    __tablename__ = "dropshipper_admin_notes"
    __table_args__ = (
        Index("ix_dropshipper_admin_notes_profile_created", "profile_id", "created_at"),
        Index("ix_dropshipper_admin_notes_dropshipper_id", "dropshipper_id"),
    )

    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_profiles.id", ondelete="CASCADE"), nullable=False
    )
    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    body: Mapped[str] = mapped_column(String(2000), nullable=False)


class DropshipCatalogImportBatch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Confirmed dropship catalog Excel import with before/after snapshot for one-click undo."""

    __tablename__ = "dropship_catalog_import_batches"
    __table_args__ = (Index("ix_ds_catalog_import_batches_created", "created_at"),)

    filename: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default=""
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    rows_updated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    snapshot_json: Mapped[str] = mapped_column(
        String(200_000), nullable=False, default="[]", server_default="[]"
    )
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    undone_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )


class DropshipCatalogChangeBatch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores previous dropship pricing/toggle values for audited one-click undo."""

    __tablename__ = "dropship_catalog_change_batches"
    __table_args__ = (Index("ix_dropship_catalog_change_batches_created_at", "created_at"),)

    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    action_type: Mapped[str] = mapped_column(String(40), nullable=False)
    summary: Mapped[str] = mapped_column(String(300), nullable=False, default="", server_default="")
    changes_json: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    undone_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )


class DropshipperPayoutAccountChangeRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Partner request to change their verified payout account (reviewed by admin)."""

    __tablename__ = "dropshipper_payout_account_change_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')", name="payout_change_status_known"
        ),
        Index("ix_ds_payout_change_dropshipper", "dropshipper_id"),
        Index("ix_ds_payout_change_status", "status"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    payout_method: Mapped[str] = mapped_column(String(24), nullable=False)
    payout_account_number: Mapped[str] = mapped_column(String(64), nullable=False)
    payout_account_name: Mapped[str] = mapped_column(String(120), nullable=False)
    bank_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    bank_branch: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reason: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    admin_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    processed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DropshipperMarketingEvent(UUIDPrimaryKeyMixin, Base):
    """Privacy-safe share and kit-UTM storefront visit counter (no IP or PII stored)."""

    __tablename__ = "dropshipper_marketing_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('share', 'visit')",
            name="ck_ds_mkt_events_type_known",
        ),
        Index(
            "ix_ds_mkt_events_ds_prod_type",
            "dropshipper_id",
            "product_id",
            "event_type",
            "created_at",
        ),
        Index("ix_ds_mkt_events_product_id", "product_id"),
    )

    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    channel: Mapped[str] = mapped_column(
        String(32), nullable=False, default="direct", server_default="direct"
    )
    session_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DropshipperWarningSeverity(StrEnum):
    WARNING = "warning"
    FINAL_WARNING = "final_warning"
    HOLD_NOTICE = "hold_notice"


class DropshipperWarning(UUIDPrimaryKeyMixin, Base):
    """Immutable audit log of admin warnings and notices sent to dropshipper partners."""

    __tablename__ = "dropshipper_warnings"
    __table_args__ = (
        CheckConstraint(
            "severity IN ('warning', 'final_warning', 'hold_notice')",
            name="ck_ds_warnings_severity_known",
        ),
        Index("ix_dropshipper_warnings_profile_id", "profile_id"),
        Index("ix_dropshipper_warnings_dropshipper_id", "dropshipper_id"),
        Index("ix_dropshipper_warnings_created_by", "created_by"),
        Index("ix_dropshipper_warnings_profile_created", "profile_id", "created_at"),
    )

    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dropshipper_profiles.id", ondelete="CASCADE"), nullable=False
    )
    dropshipper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    severity: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=DropshipperWarningSeverity.WARNING.value,
        server_default=DropshipperWarningSeverity.WARNING.value,
    )
    reason_code: Mapped[str] = mapped_column(
        String(48), nullable=False, default="custom", server_default="custom"
    )
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    email_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ReferralRewardType(StrEnum):
    DELIVERY_MILESTONE_REFERRER = "delivery_milestone_referrer"
    DELIVERY_MILESTONE_REFEREE = "delivery_milestone_referee"
    FIRST_PAID_PLAN_REFERRER = "first_paid_plan_referrer"


class ReferralRewardStatus(StrEnum):
    CREDITED = "credited"
    BLOCKED_FRAUD = "blocked_fraud"
    SKIPPED = "skipped"


class DropshipperReferralReward(UUIDPrimaryKeyMixin, Base):
    """Idempotent audit log of 1-level dropshipper referral rewards & anti-fraud blocks."""

    __tablename__ = "dropshipper_referral_rewards"
    __table_args__ = (
        UniqueConstraint(
            "referrer_id",
            "referee_id",
            "reward_type",
            name="uq_ds_referral_rewards_pair_type",
        ),
        CheckConstraint(
            "reward_type IN ('delivery_milestone_referrer', "
            "'delivery_milestone_referee', 'first_paid_plan_referrer')",
            name="ck_ds_referral_rewards_type_known",
        ),
        CheckConstraint(
            "status IN ('credited', 'blocked_fraud', 'skipped')",
            name="ck_ds_referral_rewards_status_known",
        ),
        CheckConstraint(
            "amount_bdt >= 0",
            name="ck_ds_referral_rewards_amount_non_negative",
        ),
        Index("ix_ds_referral_rewards_referrer_id", "referrer_id"),
        Index("ix_ds_referral_rewards_referee_id", "referee_id"),
        Index("ix_ds_referral_rewards_wallet_tx_id", "wallet_tx_id"),
        Index("ix_ds_referral_rewards_created_at", "created_at"),
    )

    referrer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    referee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    reward_type: Mapped[str] = mapped_column(String(40), nullable=False)
    amount_bdt: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    trigger_ref: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ReferralRewardStatus.CREDITED.value,
        server_default=ReferralRewardStatus.CREDITED.value,
    )
    fraud_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    wallet_tx_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("dropshipper_wallet_transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
