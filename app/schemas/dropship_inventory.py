"""Pydantic schemas for Dropship Inventory Reports & Catalog Excel Import."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class DemandVsStockRow(BaseModel):
    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    sku: str
    title: str
    category: str | None = None
    allow_dropshipping: bool
    dropship_price: int | None = None
    suggested_retail_price: int | None = None
    suggested_retail_below_wholesale: bool = False
    partners_listing_count: int
    units_awaiting_partner: int
    units_sent: int
    units_delivered: int
    units_returned: int
    units_ordered_total: int
    current_stock: int | None = None
    stock_held_awaiting_partner: int
    available_stock: int | None = None
    daily_velocity_7d: float
    daily_velocity_30d: float
    days_of_cover_7d: float | None = None
    days_of_cover_30d: float | None = None
    low_stock_flag: bool
    suggested_reorder_qty: int


class DemandVsStockListResponse(BaseModel):
    lead_days: int
    low_stock_threshold: int
    items: list[DemandVsStockRow]
    total: int
    page: int
    page_size: int
    pages: int


class PartnerProductReportRow(BaseModel):
    profile_id: uuid.UUID | None = None
    dropshipper_id: uuid.UUID
    shop_name: str
    product_id: uuid.UUID | None = None
    sku: str
    title: str
    units_ordered: int
    customer_revenue: int
    wholesale_total: int
    partner_profit: int
    rto_units: int
    rto_rate: float


class PartnerProductReportListResponse(BaseModel):
    items: list[PartnerProductReportRow]
    total: int
    page: int
    page_size: int
    pages: int


class HeldOrderItemLine(BaseModel):
    product_id: uuid.UUID | None = None
    sku: str
    title: str
    quantity: int


class HeldAwaitingPartnerOrderRow(BaseModel):
    order_id: uuid.UUID
    order_number: str
    dropshipper_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    shop_name: str
    customer_name: str
    phone: str
    total_units_held: int
    items: list[HeldOrderItemLine]
    created_at: datetime


class HeldOrdersListResponse(BaseModel):
    total_units_held_all: int
    items: list[HeldAwaitingPartnerOrderRow]
    total: int
    page: int
    page_size: int
    pages: int


class CatalogImportRowValues(BaseModel):
    allow_dropshipping: bool
    dropship_price: int | None = None
    min_sell_price: int | None = None
    max_sell_price: int | None = None


class CatalogImportPreviewRow(BaseModel):
    row_number: int
    sku: str
    product_id: uuid.UUID | None = None
    title: str | None = None
    valid: bool
    errors: list[str] = Field(default_factory=list)
    before: CatalogImportRowValues | None = None
    after: CatalogImportRowValues | None = None


class CatalogImportPreviewResponse(BaseModel):
    filename: str
    total_rows: int
    valid_rows: int
    invalid_rows: int
    rows: list[CatalogImportPreviewRow]


class CatalogImportConfirmItem(BaseModel):
    product_id: uuid.UUID
    sku: str
    allow_dropshipping: bool
    dropship_price: int | None = None
    min_sell_price: int | None = None
    max_sell_price: int | None = None


class CatalogImportConfirmPayload(BaseModel):
    filename: str = Field(default="dropship-catalog.xlsx", max_length=255)
    rows: list[CatalogImportConfirmItem] = Field(min_length=1, max_length=2000)


class CatalogImportBatchRead(BaseModel):
    id: uuid.UUID
    filename: str
    actor_name: str | None = None
    rows_updated: int
    undone_at: datetime | None = None
    can_undo: bool
    created_at: datetime


class CatalogImportBatchListResponse(BaseModel):
    items: list[CatalogImportBatchRead]
    total: int
