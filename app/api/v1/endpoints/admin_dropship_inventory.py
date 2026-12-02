"""Admin Dropship Inventory Reports & Catalog Excel Import endpoints (RBAC: dropshipping)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_module_access
from app.models.user import User
from app.schemas.dropship_inventory import (
    CatalogImportBatchListResponse,
    CatalogImportBatchRead,
    CatalogImportConfirmPayload,
    CatalogImportPreviewResponse,
    DemandVsStockListResponse,
    HeldOrdersListResponse,
    PartnerProductReportListResponse,
)
from app.services import dropship_inventory_report_service as inv_service

router = APIRouter()

DropshippingReader = Annotated[User, Depends(require_module_access("dropshipping", "read"))]
DropshippingWriter = Annotated[User, Depends(require_module_access("dropshipping", "write"))]
DbSession = Annotated[AsyncSession, Depends(get_db)]

_XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_response(data: bytes, filename: str) -> Response:
    return Response(
        content=data,
        media_type=_XLSX_MEDIA,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/demand-vs-stock", response_model=DemandVsStockListResponse)
async def get_demand_vs_stock(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    category: str | None = Query(default=None),
    partner_id: uuid.UUID | None = Query(default=None),
    dropship_only: bool = Query(default=False),
    lead_days: int | None = Query(default=None, ge=1, le=90),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> DemandVsStockListResponse:
    return await inv_service.get_demand_vs_stock_report(
        db,
        date_from=date_from,
        date_to=date_to,
        category=category,
        partner_id=partner_id,
        dropship_only=dropship_only,
        lead_days=lead_days,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/demand-vs-stock/export.xlsx")
async def export_demand_vs_stock(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    category: str | None = Query(default=None),
    partner_id: uuid.UUID | None = Query(default=None),
    dropship_only: bool = Query(default=False),
    lead_days: int | None = Query(default=None, ge=1, le=90),
    q: str | None = Query(default=None, max_length=120),
) -> Response:
    data = await inv_service.export_demand_vs_stock_xlsx(
        db,
        date_from=date_from,
        date_to=date_to,
        category=category,
        partner_id=partner_id,
        dropship_only=dropship_only,
        lead_days=lead_days,
        q=q,
    )
    return _xlsx_response(data, "dropship-demand-vs-stock.xlsx")


@router.get("/partner-products", response_model=PartnerProductReportListResponse)
async def get_partner_products(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    partner_id: uuid.UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> PartnerProductReportListResponse:
    return await inv_service.get_partner_products_report(
        db,
        date_from=date_from,
        date_to=date_to,
        partner_id=partner_id,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/partner-products/export.xlsx")
async def export_partner_products(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    partner_id: uuid.UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
) -> Response:
    data = await inv_service.export_partner_products_xlsx(
        db, date_from=date_from, date_to=date_to, partner_id=partner_id, q=q
    )
    return _xlsx_response(data, "dropship-partner-products.xlsx")


@router.get("/held-orders", response_model=HeldOrdersListResponse)
async def get_held_orders(
    _admin: DropshippingReader,
    db: DbSession,
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> HeldOrdersListResponse:
    return await inv_service.get_held_orders_report(db, q=q, page=page, page_size=page_size)


@router.get("/held-orders/export.xlsx")
async def export_held_orders(
    _admin: DropshippingReader,
    db: DbSession,
    q: str | None = Query(default=None, max_length=120),
) -> Response:
    data = await inv_service.export_held_orders_xlsx(db, q=q)
    return _xlsx_response(data, "dropship-held-awaiting-partner-orders.xlsx")


@router.get("/catalog-import/template.xlsx")
async def download_catalog_template(_admin: DropshippingReader) -> Response:
    data = inv_service.build_catalog_import_template_xlsx()
    return _xlsx_response(data, "dropship-catalog-template.xlsx")


@router.post("/catalog-import/preview", response_model=CatalogImportPreviewResponse)
async def preview_catalog_import(
    _admin: DropshippingWriter,
    db: DbSession,
    file: UploadFile = File(...),
) -> CatalogImportPreviewResponse:
    raw = await file.read()
    return await inv_service.preview_catalog_import(
        db, filename=file.filename or "upload.xlsx", raw_bytes=raw
    )


@router.post("/catalog-import/confirm", response_model=CatalogImportBatchRead)
async def confirm_catalog_import(
    payload: CatalogImportConfirmPayload,
    admin: DropshippingWriter,
    db: DbSession,
) -> CatalogImportBatchRead:
    return await inv_service.confirm_catalog_import(db, payload, actor=admin)


@router.get("/catalog-import/batches", response_model=CatalogImportBatchListResponse)
async def list_catalog_import_batches(
    _admin: DropshippingReader,
    db: DbSession,
    limit: int = Query(default=20, ge=1, le=100),
) -> CatalogImportBatchListResponse:
    return await inv_service.list_catalog_import_batches(db, limit=limit)


@router.post("/catalog-import/batches/{batch_id}/undo", response_model=CatalogImportBatchRead)
async def undo_catalog_import_batch(
    batch_id: uuid.UUID,
    admin: DropshippingWriter,
    db: DbSession,
) -> CatalogImportBatchRead:
    return await inv_service.undo_catalog_import_batch(db, batch_id, actor=admin)
