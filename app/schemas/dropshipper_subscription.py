"""Phase 39 Pydantic schemas for dynamic SaaS plans, subscriptions, billing & admin management."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.product import clean_line


class DropshipperPlanRead(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    description: str
    monthly_price: int
    yearly_price: int
    max_external_products: int | None
    max_monthly_offline_orders: int | None
    allow_landing_funnel: bool
    allow_incomplete_recovery: bool
    allow_capi_and_gtm: bool
    allow_custom_domain: bool
    allow_own_courier_api: bool
    hide_powered_by: bool
    is_active: bool
    sort_order: int


class DropshipperPlanListResponse(BaseModel):
    items: list[DropshipperPlanRead]


class AdminDropshipperPlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = Field(default=None, max_length=400)
    monthly_price: int | None = Field(default=None, ge=0, le=1_000_000)
    yearly_price: int | None = Field(default=None, ge=0, le=10_000_000)
    max_external_products: int | None = Field(default=None, ge=0, le=100_000)
    max_monthly_offline_orders: int | None = Field(default=None, ge=0, le=1_000_000)
    allow_landing_funnel: bool | None = None
    allow_incomplete_recovery: bool | None = None
    allow_capi_and_gtm: bool | None = None
    allow_custom_domain: bool | None = None
    allow_own_courier_api: bool | None = None
    hide_powered_by: bool | None = None
    is_active: bool | None = None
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
    subscription_grace_days: int = 3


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
