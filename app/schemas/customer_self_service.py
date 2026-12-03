"""Phase 6B schemas for customer self-cancel, return/replacement requests & reorder."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CustomerSelfCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=400)


class CustomerSelfCancelResponse(BaseModel):
    order_number: str
    status: str
    message: str


class CustomerReturnPhotoUploadResponse(BaseModel):
    upload_token: str
    preview_url: str
    expires_at: datetime | None = None


class CustomerReturnCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_type: Literal["return", "replacement"] = "return"
    reason: str = Field(min_length=5, max_length=500)
    photo_tokens: list[str] = Field(default_factory=list, max_length=4)


class CustomerReturnRead(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    customer_name: str = ""
    customer_phone: str = ""
    request_type: str
    reason: str
    status: str
    admin_note: str
    photo_count: int
    photo_urls: list[str] = Field(default_factory=list)
    created_at: datetime
    reviewed_at: datetime | None = None


class CustomerReturnListResponse(BaseModel):
    items: list[CustomerReturnRead]


class AdminReturnReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["approved", "rejected", "completed"]
    admin_note: str = Field(default="", max_length=500)


class CustomerReorderItem(BaseModel):
    product_id: uuid.UUID | None = None
    variant_id: uuid.UUID | None = None
    title: str
    slug: str
    quantity: int
    current_price: int | None = None
    added: bool
    skipped_reason: str | None = None


class CustomerReorderResponse(BaseModel):
    order_number: str
    added_count: int
    skipped_count: int
    items: list[CustomerReorderItem]
