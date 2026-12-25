"""Dropshipper order, tracking, fraud-check, wallet, payout & top-up endpoints."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request, Response, status

from app.api.deps import DbSession, RequireApprovedDropshipper, no_store
from app.core.config import settings
from app.rate_limit import courier_check_account_key, limiter
from app.schemas.customer_report import CourierCheck
from app.schemas.dropshipping import (
    DropshipOrderCreateRequest,
    DropshipOrderDetail,
    DropshipOrderListResponse,
    DropshipOrderQuoteRequest,
    DropshipOrderQuoteResponse,
    DropshipOrderTrackingResponse,
    DropshipperPayoutCancelRequest,
    DropshipperPayoutCreateRequest,
    DropshipperPayoutListResponse,
    DropshipperPayoutMethodCreate,
    DropshipperPayoutMethodListResponse,
    DropshipperPayoutMethodRead,
    DropshipperPayoutMethodUpdate,
    DropshipperPayoutRead,
    DropshipperTopupCreateRequest,
    DropshipperTopupListResponse,
    DropshipperTopupRead,
    DropshipperWalletSummary,
    DropshipperWalletTransactionListResponse,
    WalletOrderBreakdownRead,
)
from app.schemas.order import OrderIdList, PrintData
from app.services import (
    dropship_order_service,
    dropship_tracking_service,
    dropship_wallet_service,
    order_admin_service,
)
from app.services.order_risk_service import PartnerOrderRiskRead

router = APIRouter(dependencies=[Depends(no_store)])


@router.post("/orders/print-data", response_model=PrintData)
async def get_dropshipper_orders_print_data(
    payload: OrderIdList,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> PrintData:
    return await order_admin_service.partner_print_data(db, user.id, payload.ids)


@router.post("/orders/quote", response_model=DropshipOrderQuoteResponse)
async def quote_dropship_order(
    payload: DropshipOrderQuoteRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipOrderQuoteResponse:
    return await dropship_order_service.quote_order(db, user, payload)


@router.post("/orders", response_model=DropshipOrderDetail, status_code=status.HTTP_201_CREATED)
async def create_dropship_order(
    payload: DropshipOrderCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
    background: BackgroundTasks,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")] = "",
) -> DropshipOrderDetail:
    return await dropship_order_service.create_order(
        db,
        user,
        payload,
        idempotency_key=idempotency_key,
        background=background,
    )


@router.get("/orders", response_model=DropshipOrderListResponse)
async def list_dropship_orders(
    db: DbSession,
    user: RequireApprovedDropshipper,
    status_filter: str | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> DropshipOrderListResponse:
    return await dropship_order_service.list_orders(
        db, user, status=status_filter, q=q, page=page, page_size=page_size
    )


@router.get("/orders/{order_number}", response_model=DropshipOrderDetail)
async def get_dropship_order(
    order_number: str,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipOrderDetail:
    return await dropship_order_service.get_order(db, user, order_number)


@router.get("/orders/{order_number}/tracking", response_model=DropshipOrderTrackingResponse)
async def get_dropship_order_tracking(
    order_number: str,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipOrderTrackingResponse:
    return await dropship_order_service.get_order_tracking(db, user, order_number)


@router.get(
    "/orders/{order_number}/tracking-link",
    response_model=dropship_tracking_service.PartnerOrderTrackingLinkResponse,
)
async def get_dropship_order_tracking_link(
    order_number: str,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> dropship_tracking_service.PartnerOrderTrackingLinkResponse:
    return await dropship_tracking_service.get_partner_order_tracking_link(db, user, order_number)


@router.get("/fraud-check", response_model=CourierCheck)
@limiter.limit(settings.rate_limit_courier_check, key_func=courier_check_account_key)
async def dropshipper_fraud_check(
    request: Request,
    db: DbSession,
    user: RequireApprovedDropshipper,
    phone: Annotated[str, Query(min_length=6, max_length=40)],
    refresh: bool = Query(default=False),
) -> CourierCheck:
    del request
    return await dropship_order_service.fraud_check(db, phone, refresh=refresh, actor=user)


@router.get("/risk-check", response_model=PartnerOrderRiskRead)
@limiter.limit(settings.rate_limit_courier_check, key_func=courier_check_account_key)
async def dropshipper_risk_check(
    request: Request,
    db: DbSession,
    user: RequireApprovedDropshipper,
    phone: Annotated[str, Query(min_length=1, max_length=40)],
    refresh: bool = Query(default=False),
    context: Literal["order", "offline_order"] = Query(default="order"),
) -> PartnerOrderRiskRead:
    """Privacy-safe unified risk check for partners (badge, reasons, aggregate own-DB counts)."""
    from app.services import order_risk_service

    del request
    return await order_risk_service.assess_phone_risk_for_partner(
        db,
        phone,
        refresh_courier=refresh,
        actor=user,
        allow_offline_draft=(context == "offline_order"),
    )


@router.get("/wallet", response_model=DropshipperWalletSummary)
async def get_dropshipper_wallet(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperWalletSummary:
    return await dropship_wallet_service.get_wallet_summary(db, user)


@router.get("/wallet/transactions", response_model=DropshipperWalletTransactionListResponse)
async def list_dropshipper_wallet_transactions(
    db: DbSession,
    user: RequireApprovedDropshipper,
    entry_type: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> DropshipperWalletTransactionListResponse:
    return await dropship_wallet_service.list_wallet_transactions(
        db, user, entry_type=entry_type, page=page, page_size=page_size
    )


@router.get(
    "/wallet/transactions/{tx_id}/order-breakdown",
    response_model=WalletOrderBreakdownRead,
)
async def get_dropshipper_wallet_order_breakdown(
    tx_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> WalletOrderBreakdownRead:
    return await dropship_wallet_service.get_transaction_order_breakdown(db, user, tx_id)


@router.get("/wallet/statement.xlsx")
async def download_dropshipper_wallet_statement_xlsx(
    db: DbSession,
    user: RequireApprovedDropshipper,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
) -> Response:
    content = await dropship_wallet_service.export_partner_statement_xlsx(
        db, user, date_from=date_from, date_to=date_to
    )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="implesia-wallet-statement.xlsx"'},
    )


@router.post("/payouts", response_model=DropshipperPayoutRead, status_code=status.HTTP_201_CREATED)
async def create_dropshipper_payout(
    payload: DropshipperPayoutCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> DropshipperPayoutRead:
    return await dropship_wallet_service.create_payout_request(
        db, user, payload, idempotency_key=idempotency_key
    )


@router.post("/payouts/{payout_id}/cancel", response_model=DropshipperPayoutRead)
async def cancel_dropshipper_payout(
    payout_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
    payload: DropshipperPayoutCancelRequest | None = None,
) -> DropshipperPayoutRead:
    reason = payload.reason if payload is not None else "Cancelled by partner before cutoff"
    return await dropship_wallet_service.cancel_my_payout(db, user, payout_id, reason=reason)


@router.get("/payouts", response_model=DropshipperPayoutListResponse)
async def list_dropshipper_payouts(
    db: DbSession,
    user: RequireApprovedDropshipper,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> DropshipperPayoutListResponse:
    return await dropship_wallet_service.list_my_payouts(db, user, page=page, page_size=page_size)


@router.post("/topups", response_model=DropshipperTopupRead, status_code=status.HTTP_201_CREATED)
async def create_dropshipper_topup(
    payload: DropshipperTopupCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> DropshipperTopupRead:
    return await dropship_wallet_service.create_topup_request(
        db, user, payload, idempotency_key=idempotency_key
    )


@router.get("/topups", response_model=DropshipperTopupListResponse)
async def list_dropshipper_topups(
    db: DbSession,
    user: RequireApprovedDropshipper,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> DropshipperTopupListResponse:
    return await dropship_wallet_service.list_my_topups(db, user, page=page, page_size=page_size)


@router.get("/payout-methods", response_model=DropshipperPayoutMethodListResponse)
async def list_dropshipper_payout_methods(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperPayoutMethodListResponse:
    return await dropship_wallet_service.list_my_payout_methods(db, user)


@router.post(
    "/payout-methods",
    response_model=DropshipperPayoutMethodRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_dropshipper_payout_method(
    payload: DropshipperPayoutMethodCreate,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperPayoutMethodRead:
    return await dropship_wallet_service.create_my_payout_method(db, user, payload)


@router.patch("/payout-methods/{method_id}", response_model=DropshipperPayoutMethodRead)
async def update_dropshipper_payout_method(
    method_id: uuid.UUID,
    payload: DropshipperPayoutMethodUpdate,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperPayoutMethodRead:
    return await dropship_wallet_service.update_my_payout_method(db, user, method_id, payload)


@router.post("/payout-methods/{method_id}/default", response_model=DropshipperPayoutMethodRead)
async def set_default_dropshipper_payout_method(
    method_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperPayoutMethodRead:
    return await dropship_wallet_service.set_default_payout_method(db, user, method_id)


@router.delete("/payout-methods/{method_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dropshipper_payout_method(
    method_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> Response:
    await dropship_wallet_service.delete_my_payout_method(db, user, method_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
