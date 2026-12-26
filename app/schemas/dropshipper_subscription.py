"""Phase 39 Pydantic schemas for dynamic SaaS plans, subscriptions, billing & admin management."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.product import clean_line


class DropshipperPlanRead(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    name_bn: str = ""
    description: str
    description_bn: str = ""
    monthly_price: int | None
    yearly_price: int | None
    monthly_price_tbd: bool = False
    yearly_price_tbd: bool = False
    max_external_products: int | None
    max_monthly_offline_orders: int | None
    max_templates: int | None = 1
    allow_landing_funnel: bool
    max_landing_pages: int | None = None
    allow_incomplete_recovery: bool
    allow_capi_and_gtm: bool
    allow_ad_profit_analytics: bool = False
    allow_custom_domain: bool
    allow_own_courier_api: bool
    allow_priority_support: bool = False
    hide_powered_by: bool
    max_custom_pages: int = 0
    allow_multi_page_templates: bool = False
    max_sections_per_page: int = 12
    max_published_versions: int = 10
    is_public: bool = True
    highlight_badge: str | None = None
    is_active: bool
    is_price_tbd: bool = False
    sort_order: int


class DropshipperPlanListResponse(BaseModel):
    items: list[DropshipperPlanRead]
    launch_free_mode: bool = False
    launch_free_active: bool = False
    launch_free_ends_at: datetime | None = None
    launch_notice_days: int = 14
    subscription_grace_days: int = 7


class AdminDropshipperPlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=80)
    name_bn: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=400)
    description_bn: str | None = Field(default=None, max_length=400)
    monthly_price: int | None = Field(default=None, ge=0, le=1_000_000)
    yearly_price: int | None = Field(default=None, ge=0, le=10_000_000)
    monthly_price_tbd: bool | None = None
    yearly_price_tbd: bool | None = None
    max_external_products: int | None = Field(default=None, ge=0, le=100_000)
    max_monthly_offline_orders: int | None = Field(default=None, ge=0, le=1_000_000)
    max_templates: int | None = Field(default=None, ge=1, le=100)
    allow_landing_funnel: bool | None = None
    max_landing_pages: int | None = Field(default=None, ge=0, le=1000)
    allow_incomplete_recovery: bool | None = None
    allow_capi_and_gtm: bool | None = None
    allow_ad_profit_analytics: bool | None = None
    allow_custom_domain: bool | None = None
    allow_own_courier_api: bool | None = None
    allow_priority_support: bool | None = None
    hide_powered_by: bool | None = None
    is_public: bool | None = None
    highlight_badge: str | None = Field(default=None, max_length=60)
    is_active: bool | None = None
    is_price_tbd: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=100)


class DropshipperSubscriptionRead(BaseModel):
    id: uuid.UUID
    plan_id: uuid.UUID
    plan_slug: str
    plan_name: str
    billing_cycle: Literal["monthly", "yearly"]
    status: Literal["active", "grace", "expired"]
    auto_renew: bool
    current_period_start: datetime | None
    current_period_end: datetime | None
    grace_ends_at: datetime | None
    warned_7d_at: datetime | None
    warned_3d_at: datetime | None
    warned_1d_at: datetime | None
    order_hold_active: bool = False
    order_hold_started_at: datetime | None = None
    payment_method: str | None = None
    is_admin_granted: bool = False


class DropshipperSubscriptionUsage(BaseModel):
    external_products_count: int
    monthly_offline_orders_count: int


class EffectivePlanResponse(BaseModel):
    plan: DropshipperPlanRead
    subscription: DropshipperSubscriptionRead | None
    in_grace_period: bool
    days_remaining: int | None
    usage: DropshipperSubscriptionUsage
    order_hold_active: bool = False
    order_hold_started_at: datetime | None = None
    subscription_expiry_policy: str = "downgrade_to_free"
    launch_free_mode: bool = False
    launch_free_active: bool = False
    launch_free_ends_at: datetime | None = None
    subscription_grace_days: int = 7


class SubscribeWalletRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: uuid.UUID
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    auto_renew: bool = True


class ManualPlanPaymentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: uuid.UUID
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    payment_method: Literal["bkash", "nagad", "rocket", "bangla_qr", "bank"] = "bkash"
    sender_number: str = Field(min_length=6, max_length=32)
    transaction_id: str = Field(min_length=4, max_length=120)

    @field_validator("sender_number", "transaction_id")
    @classmethod
    def _clean(cls, value: str) -> str:
        return clean_line(value, 120)


class PlanPaymentRequestRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    plan_id: uuid.UUID
    plan_slug: str
    plan_name: str
    billing_cycle: str
    amount: int
    payment_method: str
    sender_number: str
    transaction_id: str
    status: str
    admin_note: str
    processed_at: datetime | None
    created_at: datetime
    has_duplicate_trx_id: bool = False


class PlanPaymentRequestListResponse(BaseModel):
    items: list[PlanPaymentRequestRead]
    total: int


class AdminPlanPaymentReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    admin_note: str = Field(default="", max_length=500)


class AutoRenewUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_renew: bool


class PublicStorePlanFeatures(BaseModel):
    allow_landing_funnel: bool = False
    hide_powered_by: bool = False


class DropshipperSubscriptionPeriodRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    plan_id: uuid.UUID
    plan_slug: str
    plan_name: str
    plan_name_bn: str = ""
    billing_cycle: str
    period_start: datetime
    period_end: datetime | None
    amount: int
    payment_method: str
    payment_reference: str | None
    status: str
    approved_by: uuid.UUID | None
    approved_by_name: str | None = None
    reason: str | None
    created_at: datetime


class DropshipperAccountEventRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    event_type: str
    actor_type: str
    actor_user_id: uuid.UUID | None
    actor_name: str | None = None
    occurred_at: datetime
    plan_id: uuid.UUID | None
    plan_slug: str | None = None
    plan_name: str | None = None
    amount: int | None
    method: str | None
    reference: str | None
    status: str | None
    reason: str | None
    metadata: dict[str, Any] = Field(default_factory=dict)


class PartnerHistoryResponse(BaseModel):
    periods: list[DropshipperSubscriptionPeriodRead]
    events: list[DropshipperAccountEventRead]
    items: list[dict[str, Any]] = Field(default_factory=list)
    total: int = 0


class AdminGrantSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: uuid.UUID
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    duration_days: int = Field(default=30, ge=1, le=3650)
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        cleaned = clean_line(value, 500)
        if len(cleaned) < 3:
            raise ValueError("Reason must be at least 3 characters")
        return cleaned


class UpgradeQuoteResponse(BaseModel):
    plan_id: uuid.UUID
    plan_slug: str
    plan_name: str
    billing_cycle: Literal["monthly", "yearly"]
    full_price: int
    credit_amount: int
    prorated_price: int
    remaining_days: int
    total_days: int
    is_upgrade: bool
    current_plan_name: str | None = None
    available_balance: int = 0
