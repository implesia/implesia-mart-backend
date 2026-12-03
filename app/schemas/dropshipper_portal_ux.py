"""Pydantic schemas for Phase 4B Dropshipper Portal UX endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class OnboardingStepRead(BaseModel):
    key: str
    completed: bool
    href: str


class OnboardingChecklistResponse(BaseModel):
    steps: list[OnboardingStepRead]
    completed_count: int
    total_count: int
    percent: int
    dismissed: bool
    help_video_url: str | None = None
    store_slug: str | None = None


class BulkAddCatalogPayload(BaseModel):
    product_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class BulkAddCatalogResponse(BaseModel):
    added: int
    skipped: int


class BulkConfirmOrdersPayload(BaseModel):
    order_numbers: list[str] = Field(min_length=1, max_length=50)


class BulkConfirmOrderFailure(BaseModel):
    order_number: str
    reason: str


class BulkConfirmOrdersResponse(BaseModel):
    confirmed: list[str]
    failed: list[BulkConfirmOrderFailure]


class PartnerBillingHistoryItem(BaseModel):
    id: uuid.UUID
    source: Literal["manual_payment", "wallet_payment"]
    plan_name: str
    billing_cycle: str
    amount: int
    payment_method: str
    transaction_id: str
    status: str
    created_at: datetime
    processed_at: datetime | None = None
    note: str = ""


class PartnerBillingHistoryResponse(BaseModel):
    items: list[PartnerBillingHistoryItem]
    total: int


class PayoutAccountChangeCreate(BaseModel):
    payout_method: Literal["bkash", "nagad", "rocket", "bank"]
    payout_account_number: str = Field(min_length=6, max_length=64)
    payout_account_name: str = Field(min_length=2, max_length=120)
    bank_name: str | None = Field(default=None, max_length=120)
    bank_branch: str | None = Field(default=None, max_length=120)
    reason: str = Field(min_length=2, max_length=500)


class PayoutAccountChangeRead(BaseModel):
    id: uuid.UUID
    payout_method: str
    payout_account_number: str
    payout_account_name: str
    bank_name: str | None = None
    bank_branch: str | None = None
    reason: str
    status: str
    admin_note: str
    created_at: datetime
    processed_at: datetime | None = None


class PayoutAccountChangeListResponse(BaseModel):
    items: list[PayoutAccountChangeRead]
    total: int
