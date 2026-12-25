"""Phase 6A Pydantic schemas for bulk pricing rules, payout batches & risk automation."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class BulkPricingRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    category_id: uuid.UUID | None = None
    wholesale_mode: Literal["cost_plus_percent", "retail_minus_percent"] = "cost_plus_percent"
    wholesale_percent: float = Field(ge=0, le=200)
    min_sell_percent_of_retail: float | None = Field(default=None, ge=0, le=200)
    round_to: Literal[1, 5, 10, 50, 100] = 10
    enable_dropshipping: bool | None = None


class BulkPricingPreviewRow(BaseModel):
    product_id: uuid.UUID
    title: str
    retail_price: int
    cost_price: float | None
    old_allow_dropshipping: bool
    new_allow_dropshipping: bool
    old_dropship_price: int | None
    new_dropship_price: int | None
    old_min_sell_price: int | None
    new_min_sell_price: int | None
    missing_cost_warning: bool = False
    skipped_reason: str | None = None


class BulkPricingPreviewResponse(BaseModel):
    total_matched: int
    affected_count: int
    missing_cost_count: int
    rows: list[BulkPricingPreviewRow]


class BulkToggleDropshippingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    category_id: uuid.UUID | None = None
    allow_dropshipping: bool


class CatalogBatchApplyResponse(BaseModel):
    batch_id: uuid.UUID | None
    updated_count: int
    skipped_count: int
    missing_cost_count: int = 0


class CatalogBatchRead(BaseModel):
    id: uuid.UUID
    action_type: str
    summary: str
    affected_count: int
    undone_at: datetime | None
    created_at: datetime


class CatalogBatchListResponse(BaseModel):
    items: list[CatalogBatchRead]


class PayoutBulkMarkPaidItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payout_id: uuid.UUID
    payment_reference: str = Field(min_length=2, max_length=120)
    admin_note: str = Field(default="", max_length=400)


class PayoutBulkMarkPaidRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PayoutBulkMarkPaidItem] = Field(min_length=1, max_length=200)


class PayoutBulkMarkPaidFailure(BaseModel):
    payout_id: str
    reason: str


class PayoutBulkMarkPaidResponse(BaseModel):
    paid_count: int
    failed: list[PayoutBulkMarkPaidFailure]


class PayoutBatchImportPreviewRow(BaseModel):
    row_number: int
    payout_id: str
    shop_name: str
    amount: int | None
    payment_reference: str
    admin_note: str
    valid: bool
    error: str | None = None


class PayoutBatchImportPreviewResponse(BaseModel):
    total_rows: int
    valid_count: int
    invalid_count: int
    rows: list[PayoutBatchImportPreviewRow]


class AutoSuspendSimulatedPartner(BaseModel):
    profile_id: uuid.UUID
    shop_name: str
    delivered_count: int
    returned_count: int
    rto_percent: float


class AutoSuspendEvaluateResponse(BaseModel):
    enabled: bool
    dry_run: bool
    simulation_only: bool = False
    evaluated_count: int
    suspended_partner_ids: list[uuid.UUID]
    affected_partners: list[AutoSuspendSimulatedPartner] = Field(default_factory=list)
