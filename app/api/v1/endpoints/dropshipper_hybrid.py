"""Phase 38 partner hybrid SaaS endpoints (/api/v1/dropshipper/*)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Header,
    Query,
    Request,
    UploadFile,
    status,
)

from app.api.deps import DbSession, RequireApprovedDropshipper, no_store
from app.core.config import settings
from app.rate_limit import limiter, partner_account_key
from app.schemas.dropshipper_hybrid import (
    AdSpendCreateRequest,
    AdSpendListResponse,
    AdSpendRead,
    DropshipOfflineOrderCreateRequest,
    DropshipperAnalyticsOverview,
    DropshipperIncompleteOrderListResponse,
    DropshipperIncompleteOrderRead,
    DropshipperIncompleteOrderUpdate,
    DropshipSelfOrderStatusUpdate,
    ExternalProductCreate,
    ExternalProductImageUploadResponse,
    ExternalProductListResponse,
    ExternalProductRead,
    ExternalProductUpdate,
)
from app.schemas.dropshipping import DropshipOrderDetail
from app.services import dropshipper_hybrid_service

router = APIRouter(dependencies=[Depends(no_store)])


# ---------------------------------------------------------------------------
# External Products CRUD
# ---------------------------------------------------------------------------


@router.get("/external-products", response_model=ExternalProductListResponse)
async def list_external_products(
    db: DbSession,
    user: RequireApprovedDropshipper,
    q: str | None = Query(default=None, max_length=120),
    active_only: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=100, ge=1, le=200),
) -> ExternalProductListResponse:
    return await dropshipper_hybrid_service.list_external_products(
        db, user, q=q, active_only=active_only, page=page, limit=limit
    )


@router.get("/external-products/{product_id}", response_model=ExternalProductRead)
async def get_external_product(
    product_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> ExternalProductRead:
    return await dropshipper_hybrid_service.get_external_product(db, user, product_id)


@router.post(
    "/external-products",
    response_model=ExternalProductRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_external_product(
    payload: ExternalProductCreate,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> ExternalProductRead:
    return await dropshipper_hybrid_service.create_external_product(db, user, payload)


@router.post(
    "/external-products/upload-image",
    response_model=ExternalProductImageUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(settings.rate_limit_partner_upload, key_func=partner_account_key)
async def upload_external_product_image(
    request: Request,
    _user: RequireApprovedDropshipper,
    file: Annotated[UploadFile, File()],
) -> ExternalProductImageUploadResponse:
    del request
    url = await dropshipper_hybrid_service.upload_external_product_image(file)
    return ExternalProductImageUploadResponse(url=url)


@router.patch("/external-products/{product_id}", response_model=ExternalProductRead)
async def update_external_product(
    product_id: uuid.UUID,
    payload: ExternalProductUpdate,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> ExternalProductRead:
    return await dropshipper_hybrid_service.update_external_product(db, user, product_id, payload)


@router.delete("/external-products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_external_product(
    product_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> None:
    await dropshipper_hybrid_service.delete_external_product(db, user, product_id)


# ---------------------------------------------------------------------------
# Offline Orders, 1-Click Send to Implesia & Self-Fulfillment Status
# ---------------------------------------------------------------------------


@router.post(
    "/orders/offline",
    response_model=DropshipOrderDetail,
    status_code=status.HTTP_201_CREATED,
)
async def create_offline_order(
    payload: DropshipOfflineOrderCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
    background: BackgroundTasks,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")] = "",
) -> DropshipOrderDetail:
    return await dropshipper_hybrid_service.create_offline_order(
        db,
        user,
        payload,
        idempotency_key=idempotency_key,
        background=background,
    )


@router.post("/orders/{order_number}/send-to-implesia", response_model=DropshipOrderDetail)
async def send_order_to_implesia(
    order_number: str,
    db: DbSession,
    user: RequireApprovedDropshipper,
    background: BackgroundTasks,
) -> DropshipOrderDetail:
    return await dropshipper_hybrid_service.send_order_to_implesia(
        db,
        user,
        order_number,
        background=background,
    )


@router.patch("/orders/{order_number}/self-status", response_model=DropshipOrderDetail)
async def update_self_fulfilled_order_status(
    order_number: str,
    payload: DropshipSelfOrderStatusUpdate,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipOrderDetail:
    return await dropshipper_hybrid_service.update_self_fulfilled_order_status(
        db, user, order_number, payload
    )


# ---------------------------------------------------------------------------
# Incomplete Checkout Recovery
# ---------------------------------------------------------------------------


@router.get("/incomplete-orders", response_model=DropshipperIncompleteOrderListResponse)
async def list_incomplete_orders(
    db: DbSession,
    user: RequireApprovedDropshipper,
    status_filter: str | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=200, ge=1, le=500),
) -> DropshipperIncompleteOrderListResponse:
    return await dropshipper_hybrid_service.list_incomplete_orders(
        db, user, status_filter=status_filter, q=q, limit=limit
    )


@router.get(
    "/incomplete-orders/{record_id}",
    response_model=DropshipperIncompleteOrderRead,
)
async def get_incomplete_order(
    record_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperIncompleteOrderRead:
    return await dropshipper_hybrid_service.get_incomplete_order(db, user, record_id)


@router.patch(
    "/incomplete-orders/{record_id}",
    response_model=DropshipperIncompleteOrderRead,
)
async def update_incomplete_order(
    record_id: uuid.UUID,
    payload: DropshipperIncompleteOrderUpdate,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperIncompleteOrderRead:
    return await dropshipper_hybrid_service.update_incomplete_order(db, user, record_id, payload)


# ---------------------------------------------------------------------------
# Ad Spend & True Net Profit Analytics
# ---------------------------------------------------------------------------


@router.get("/analytics/ad-spend", response_model=AdSpendListResponse)
async def list_ad_spends(
    db: DbSession,
    user: RequireApprovedDropshipper,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
) -> AdSpendListResponse:
    return await dropshipper_hybrid_service.list_ad_spends(
        db, user, date_from=date_from, date_to=date_to
    )


@router.post(
    "/analytics/ad-spend",
    response_model=AdSpendRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_ad_spend(
    payload: AdSpendCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> AdSpendRead:
    return await dropshipper_hybrid_service.create_ad_spend(db, user, payload)


@router.delete("/analytics/ad-spend/{spend_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ad_spend(
    spend_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> None:
    await dropshipper_hybrid_service.delete_ad_spend(db, user, spend_id)


@router.get("/analytics/overview", response_model=DropshipperAnalyticsOverview)
async def get_analytics_overview(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperAnalyticsOverview:
    return await dropshipper_hybrid_service.get_partner_analytics_overview(db, user)
