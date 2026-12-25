"""Admin Dropshipper Management Console endpoints (RBAC module: dropshipping)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_module_access
from app.models.user import User
from app.schemas.admin_dropshipper_console import (
    AdminConsoleOverviewRead,
    AdminEventListResponse,
    AdminGrantPlanPayload,
    AdminSubscriptionListResponse,
    AdminSubscriptionsOverviewRead,
    AdminWalletAdjustmentListResponse,
    InventoryDemandListResponse,
    PartnerAdminNoteCreate,
    PartnerAdminNoteListResponse,
    PartnerAdminNoteRead,
    PartnerOrdersTabResponse,
    PartnerPerformanceListResponse,
    PartnerSubscriptionTabResponse,
    PartnerWalletTabResponse,
)
from app.services import admin_dropshipper_console_service as console_service

router = APIRouter()

DropshippingReader = Annotated[User, Depends(require_module_access("dropshipping", "read"))]
DropshippingWriter = Annotated[User, Depends(require_module_access("dropshipping", "write"))]
DbSession = Annotated[AsyncSession, Depends(get_db)]

_XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_response(content: bytes, filename: str) -> Response:
    return Response(
        content=content,
        media_type=_XLSX_MEDIA,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/console/overview", response_model=AdminConsoleOverviewRead)
async def get_console_overview(
    _admin: DropshippingReader,
    db: DbSession,
) -> AdminConsoleOverviewRead:
    return await console_service.get_console_overview(db)


@router.get("/console/subscriptions/overview", response_model=AdminSubscriptionsOverviewRead)
async def get_subscriptions_overview(
    _admin: DropshippingReader,
    db: DbSession,
) -> AdminSubscriptionsOverviewRead:
    return await console_service.get_subscriptions_overview(db)


@router.get("/console/subscriptions", response_model=AdminSubscriptionListResponse)
async def list_subscriptions(
    _admin: DropshippingReader,
    db: DbSession,
    plan: str | None = Query(default=None),
    status: str | None = Query(default=None),
    expiring_in_days: int | None = Query(default=None, ge=1, le=365),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    sort_by: str = Query(default="period_end"),
    sort_dir: str = Query(default="asc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> AdminSubscriptionListResponse:
    return await console_service.list_subscriptions(
        db,
        plan=plan,
        status=status,
        expiring_in_days=expiring_in_days,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get("/console/subscriptions/export.xlsx")
async def export_subscriptions(
    _admin: DropshippingReader,
    db: DbSession,
    plan: str | None = Query(default=None),
    status: str | None = Query(default=None),
    expiring_in_days: int | None = Query(default=None, ge=1, le=365),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    sort_by: str = Query(default="period_end"),
    sort_dir: str = Query(default="asc"),
) -> Response:
    data = await console_service.export_subscriptions_xlsx(
        db,
        plan=plan,
        status=status,
        expiring_in_days=expiring_in_days,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    return _xlsx_response(data, "dropshipper-subscriptions.xlsx")


@router.get("/console/partners/export.xlsx")
async def export_partners(
    _admin: DropshippingReader,
    db: DbSession,
    status: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
) -> Response:
    data = await console_service.export_partners_xlsx(db, status=status, q=q)
    return _xlsx_response(data, "dropshipper-partners.xlsx")


@router.get(
    "/console/partners/{profile_id}/orders",
    response_model=PartnerOrdersTabResponse,
)
async def get_partner_orders(
    profile_id: uuid.UUID,
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    status: str | None = Query(default=None),
    source: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> PartnerOrdersTabResponse:
    return await console_service.get_partner_orders_tab(
        db,
        profile_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        source=source,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/console/partners/{profile_id}/orders/export.xlsx")
async def export_partner_orders(
    profile_id: uuid.UUID,
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    status: str | None = Query(default=None),
    source: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
) -> Response:
    data = await console_service.export_partner_orders_xlsx(
        db,
        profile_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        source=source,
        q=q,
    )
    return _xlsx_response(data, f"partner-{profile_id}-orders.xlsx")


@router.get(
    "/console/partners/{profile_id}/subscription",
    response_model=PartnerSubscriptionTabResponse,
)
async def get_partner_subscription(
    profile_id: uuid.UUID,
    _admin: DropshippingReader,
    db: DbSession,
) -> PartnerSubscriptionTabResponse:
    return await console_service.get_partner_subscription_tab(db, profile_id)


@router.post(
    "/console/partners/{profile_id}/grant-plan",
    response_model=PartnerSubscriptionTabResponse,
)
async def grant_partner_plan(
    profile_id: uuid.UUID,
    payload: AdminGrantPlanPayload,
    admin: DropshippingWriter,
    db: DbSession,
) -> PartnerSubscriptionTabResponse:
    return await console_service.grant_partner_plan(db, profile_id, payload, actor=admin)


@router.get(
    "/console/partners/{profile_id}/wallet",
    response_model=PartnerWalletTabResponse,
)
async def get_partner_wallet(
    profile_id: uuid.UUID,
    _admin: DropshippingReader,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
    entry_type: str | None = Query(default=None),
) -> PartnerWalletTabResponse:
    return await console_service.get_partner_wallet_tab(
        db, profile_id, limit=limit, entry_type=entry_type
    )


@router.get(
    "/console/partners/{profile_id}/events",
    response_model=AdminEventListResponse,
)
async def get_partner_events(
    profile_id: uuid.UUID,
    _admin: DropshippingReader,
    db: DbSession,
    event_type: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> AdminEventListResponse:
    return await console_service.list_events(
        db,
        profile_id=profile_id,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/console/partners/{profile_id}/notes",
    response_model=PartnerAdminNoteListResponse,
)
async def list_partner_notes(
    profile_id: uuid.UUID,
    _admin: DropshippingReader,
    db: DbSession,
) -> PartnerAdminNoteListResponse:
    return await console_service.list_partner_notes(db, profile_id)


@router.post(
    "/console/partners/{profile_id}/notes",
    response_model=PartnerAdminNoteRead,
)
async def create_partner_note(
    profile_id: uuid.UUID,
    payload: PartnerAdminNoteCreate,
    admin: DropshippingWriter,
    db: DbSession,
) -> PartnerAdminNoteRead:
    return await console_service.create_partner_note(db, profile_id, payload.body, actor=admin)


@router.get("/console/events", response_model=AdminEventListResponse)
async def list_global_events(
    _admin: DropshippingReader,
    db: DbSession,
    event_type: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> AdminEventListResponse:
    return await console_service.list_events(
        db,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/console/events/export.xlsx")
async def export_global_events(
    _admin: DropshippingReader,
    db: DbSession,
    event_type: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
) -> Response:
    data = await console_service.export_events_xlsx(
        db, event_type=event_type, date_from=date_from, date_to=date_to, q=q
    )
    return _xlsx_response(data, "dropshipper-activity-log.xlsx")


@router.get("/console/wallet-adjustments", response_model=AdminWalletAdjustmentListResponse)
async def list_wallet_adjustments(
    _admin: DropshippingReader,
    db: DbSession,
    q: str | None = Query(default=None, max_length=120),
    entry_type: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> AdminWalletAdjustmentListResponse:
    return await console_service.list_wallet_adjustments(
        db, q=q, entry_type=entry_type, page=page, page_size=page_size
    )


@router.get("/console/wallet-adjustments/export.xlsx")
async def export_wallet_adjustments(
    _admin: DropshippingReader,
    db: DbSession,
    q: str | None = Query(default=None, max_length=120),
    entry_type: str | None = Query(default=None),
) -> Response:
    data = await console_service.export_wallet_adjustments_xlsx(db, q=q, entry_type=entry_type)
    return _xlsx_response(data, "dropshipper-wallet-adjustments.xlsx")


@router.get("/console/reports/performance", response_model=PartnerPerformanceListResponse)
async def list_partner_performance(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    sort_by: str = Query(default="orders_received"),
    sort_dir: str = Query(default="desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> PartnerPerformanceListResponse:
    return await console_service.list_partner_performance(
        db,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get("/console/reports/performance/export.xlsx")
async def export_partner_performance(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    sort_by: str = Query(default="orders_received"),
    sort_dir: str = Query(default="desc"),
) -> Response:
    data = await console_service.export_partner_performance_xlsx(
        db, date_from=date_from, date_to=date_to, q=q, sort_by=sort_by, sort_dir=sort_dir
    )
    return _xlsx_response(data, "dropshipper-partner-performance.xlsx")


@router.get("/console/reports/inventory-demand", response_model=InventoryDemandListResponse)
async def list_inventory_demand(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> InventoryDemandListResponse:
    return await console_service.list_inventory_demand(
        db, date_from=date_from, date_to=date_to, q=q, page=page, page_size=page_size
    )


@router.get("/console/reports/inventory-demand/export.xlsx")
async def export_inventory_demand(
    _admin: DropshippingReader,
    db: DbSession,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
) -> Response:
    data = await console_service.export_inventory_demand_xlsx(
        db, date_from=date_from, date_to=date_to, q=q
    )
    return _xlsx_response(data, "dropshipper-inventory-demand.xlsx")
