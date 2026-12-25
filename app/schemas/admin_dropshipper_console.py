"""Pydantic schemas for the Admin Dropshipper Management Console."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class AdminConsoleOverviewRead(BaseModel):
    enabled: bool
    total_partners: int
    pending_count: int
    approved_count: int
    rejected_count: int
    suspended_count: int
    partners_on_hold: int
    pending_payouts_count: int
    pending_topups_count: int
    pending_plan_payments_count: int
    orders_awaiting_partner: int
    today_dropship_orders: int
    today_dropship_revenue: int
    rto_orders_count: int
    total_dropship_orders: int
    rto_rate: float
    total_pending_balance: int
    total_available_balance: int
    total_locked_balance: int
    subscriptions_expiring_7d: int
    catalog_products_count: int


class MonthlyRevenuePoint(BaseModel):
    month: str
    manual_payments: int
    wallet_payments: int
    total: int


class AdminSubscriptionsOverviewRead(BaseModel):
    active_paid_total: int
    active_paid_by_plan: dict[str, int]
    new_this_month: int
    renewals_this_month: int
    expired_count: int
    grace_count: int
    on_hold_count: int
    mrr_estimate: int
    revenue_by_month: list[MonthlyRevenuePoint]


class AdminSubscriptionRowRead(BaseModel):
    profile_id: uuid.UUID
    dropshipper_id: uuid.UUID
    shop_name: str
    shop_phone: str
    partner_status: str
    plan_slug: str
    plan_name: str
    billing_cycle: str
    status: str
    order_hold_active: bool
    auto_renew: bool
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    days_remaining: int | None = None
    last_payment_at: datetime | None = None
    last_payment_amount: int | None = None
    last_payment_method: str | None = None
    last_payment_trx: str | None = None


class AdminSubscriptionListResponse(BaseModel):
    items: list[AdminSubscriptionRowRead]
    total: int
    page: int
    page_size: int
    pages: int


class PartnerOrdersMetricsRead(BaseModel):
    received: int
    confirmed: int
    sent_to_implesia: int
    delivered: int
    cancelled: int
    returned: int
    delivery_rate: float
    cancel_rate: float
    rto_rate: float
    by_source: dict[str, int]
    total_revenue: int
    total_profit: int


class PartnerOrderItemRow(BaseModel):
    id: uuid.UUID
    number: str
    status: str
    partner_fulfillment_status: str | None = None
    origin: str
    source_bucket: Literal["storefront", "offline", "external"]
    customer_name: str
    phone: str
    total: int
    dropship_profit_amount: int | None = None
    created_at: datetime


class PartnerOrdersTabResponse(BaseModel):
    metrics: PartnerOrdersMetricsRead
    items: list[PartnerOrderItemRow]
    total: int
    page: int
    page_size: int
    pages: int


class SubscriptionHistoryItemRead(BaseModel):
    id: uuid.UUID
    kind: Literal["period", "payment_request"]
    plan_slug: str
    plan_name: str
    billing_cycle: str
    amount: int
    source: str
    payment_method: str
    transaction_id: str
    status: str
    started_at: datetime | None = None
    ends_at: datetime | None = None
    created_at: datetime
    approver_name: str | None = None
    note: str = ""


class PartnerSubscriptionTabResponse(BaseModel):
    plan_slug: str
    plan_name: str
    billing_cycle: str
    status: str
    order_hold_active: bool
    auto_renew: bool
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    grace_ends_at: datetime | None = None
    days_remaining: int | None = None
    history: list[SubscriptionHistoryItemRead]


class AdminGrantPlanPayload(BaseModel):
    plan_slug: str = Field(min_length=1, max_length=32)
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    duration_days: int = Field(default=30, ge=1, le=730)
    reason: str = Field(min_length=2, max_length=500)


class PartnerWalletEntryRead(BaseModel):
    id: uuid.UUID
    entry_type: str
    bucket: str
    amount: int
    balance_after: int | None = None
    order_number: str | None = None
    note: str
    created_at: datetime


class PartnerPayoutSummaryRow(BaseModel):
    id: uuid.UUID
    amount: int
    status: str
    payout_method: str
    payout_account_number: str
    bank_name: str | None = None
    bank_branch: str | None = None
    routing_number: str | None = None
    transaction_id: str | None = None
    admin_note: str = ""
    created_at: datetime
    processed_at: datetime | None = None


class PartnerTopupSummaryRow(BaseModel):
    id: uuid.UUID
    amount: int
    status: str
    payment_method: str
    sender_number: str = ""
    transaction_id: str
    admin_note: str = ""
    created_at: datetime
    processed_at: datetime | None = None


class PartnerSubscriptionPaymentRow(BaseModel):
    id: uuid.UUID
    plan_name: str
    billing_cycle: str
    amount: int
    payment_method: str
    sender_number: str = ""
    transaction_id: str = ""
    status: str
    admin_note: str = ""
    created_at: datetime
    processed_at: datetime | None = None


class PartnerSavedPayoutMethodRow(BaseModel):
    id: uuid.UUID
    method: str
    account_name: str
    account_number: str
    bank_name: str | None = None
    branch_name: str | None = None
    routing_number: str | None = None
    is_default: bool = False
    is_verified: bool = True


class PartnerAccountEventRead(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    shop_name: str | None = None
    event_type: str
    actor_name: str | None = None
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class PartnerWalletTabResponse(BaseModel):
    pending_balance: int
    available_balance: int
    locked_withdrawal_balance: int
    total_earned: int
    total_withdrawn: int
    in_transit_orders_count: int = 0
    rto_reserve_amount: int = 0
    withdrawable_balance: int = 0
    payout_method: str
    payout_account_number: str
    payout_account_name: str
    bank_name: str | None = None
    bank_branch: str | None = None
    saved_payout_methods: list[PartnerSavedPayoutMethodRow] = Field(default_factory=list)
    ledger: list[PartnerWalletEntryRead]
    ledger_total: int
    payouts: list[PartnerPayoutSummaryRow]
    topups: list[PartnerTopupSummaryRow]
    subscription_payments: list[PartnerSubscriptionPaymentRow] = Field(default_factory=list)
    payout_account_changes: list[PartnerAccountEventRead]


class AdminEventListResponse(BaseModel):
    items: list[PartnerAccountEventRead]
    total: int
    page: int
    page_size: int
    pages: int


class PartnerAdminNoteRead(BaseModel):
    id: uuid.UUID
    profile_id: uuid.UUID
    dropshipper_id: uuid.UUID
    author_id: uuid.UUID | None = None
    author_name: str | None = None
    body: str
    created_at: datetime


class PartnerAdminNoteCreate(BaseModel):
    body: str = Field(min_length=2, max_length=2000)


class PartnerAdminNoteListResponse(BaseModel):
    items: list[PartnerAdminNoteRead]
    total: int


class AdminWalletAdjustmentRow(BaseModel):
    id: uuid.UUID
    dropshipper_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    shop_name: str
    entry_type: str = "admin_adjustment"
    bucket: str
    amount: int
    balance_after: int | None = None
    note: str
    created_at: datetime


class AdminWalletAdjustmentListResponse(BaseModel):
    items: list[AdminWalletAdjustmentRow]
    total: int
    page: int
    page_size: int
    pages: int


class PartnerPerformanceRow(BaseModel):
    profile_id: uuid.UUID
    dropshipper_id: uuid.UUID
    shop_name: str
    shop_phone: str
    status: str
    tier: str
    plan_name: str
    orders_received: int
    orders_delivered: int
    orders_cancelled: int
    orders_returned: int
    delivery_rate: float
    cancel_rate: float
    rto_rate: float
    gross_revenue: int
    available_balance: int


class PartnerPerformanceListResponse(BaseModel):
    items: list[PartnerPerformanceRow]
    total: int
    page: int
    page_size: int
    pages: int


class InventoryDemandRow(BaseModel):
    product_id: uuid.UUID
    slug: str
    title: str
    dropship_price: int | None = None
    stock_quantity: int | None = None
    orders_count: int
    units_ordered: int
    gross_sales: int


class InventoryDemandListResponse(BaseModel):
    items: list[InventoryDemandRow]
    total: int
    page: int
    page_size: int
    pages: int
