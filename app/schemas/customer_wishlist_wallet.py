from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import WriteModel


class WishlistItemInput(WriteModel):
    product_id: UUID
    variant_id: UUID | None = None


class WishlistCheckRequest(WriteModel):
    product_ids: list[UUID] = Field(default_factory=list, max_length=100)


class WishlistItemRead(BaseModel):
    id: UUID
    product_id: UUID
    variant_id: UUID | None = None
    title: str
    slug: str
    image_src: str
    price: int
    compare_at_price: int | None = None
    in_stock: bool = True
    variant_label: str = ""
    added_at: datetime


class WishlistListResponse(BaseModel):
    items: list[WishlistItemRead]
    count: int


class WishlistToggleResponse(BaseModel):
    wishlisted: bool
    item_id: UUID | None = None
    count: int


class WishlistCheckResponse(BaseModel):
    wishlisted_product_ids: list[UUID]
    count: int


class CustomerWalletTransactionRead(BaseModel):
    id: UUID
    entry_type: str
    amount: int
    balance_after: int
    order_id: UUID | None = None
    order_number: str = ""
    actor_name: str = ""
    note: str = ""
    created_at: datetime


class CustomerWalletTransactionsPage(BaseModel):
    items: list[CustomerWalletTransactionRead]
    total: int
    page: int
    page_size: int
    pages: int


class CustomerWalletRead(BaseModel):
    balance: int
    total_credited: int
    total_debited: int
    transactions: CustomerWalletTransactionsPage


class AdminCustomerWalletRead(CustomerWalletRead):
    user_id: UUID
    customer_name: str
    phone: str
    email: str


class AdminWalletAdjustmentWrite(WriteModel):
    direction: Literal["credit", "debit"]
    amount: int = Field(gt=0, le=500_000)
    reason: str = Field(min_length=3, max_length=280)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        text = value.strip()
        if len(text) < 3:
            raise ValueError("Reason must be at least 3 characters")
        return text
