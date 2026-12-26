"""Admin customer report by phone, and the live courier check."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import CurrentUser, DbSession, no_store, require_module_access
from app.core.config import settings
from app.rate_limit import courier_check_account_key, limiter
from app.schemas.customer_report import CourierCheck, CustomerReport
from app.schemas.customer_wishlist_wallet import (
    AdminCustomerWalletRead,
    AdminWalletAdjustmentWrite,
)
from app.services import customer_report_service, customer_wallet_service, order_risk_service
from app.services.order_risk_service import AdminOrderRiskRead

router = APIRouter(
    dependencies=[
        Depends(no_store),
        # The order list stays closed to a read_only viewer. This report and
        # its refresh stay open, the same opt-out as GET /admin/orders/new.
        Depends(require_module_access("orders", "read", viewer_read=True)),
    ]
)


@router.get("/report", response_model=CustomerReport)
async def customer_phone_report(
    db: DbSession,
    phone: Annotated[str, Query(min_length=1, max_length=40)],
) -> CustomerReport:
    return await customer_report_service.customer_report(db, phone)


@router.post("/report/courier-check", response_model=CourierCheck)
@limiter.limit(settings.rate_limit_courier_check)
@limiter.limit(settings.rate_limit_courier_check, key_func=courier_check_account_key)
async def refresh_customer_courier_check(
    request: Request,
    db: DbSession,
    phone: Annotated[str, Query(min_length=1, max_length=40)],
) -> CourierCheck:
    del request
    return await customer_report_service.refresh_courier(db, phone)


@router.get("/risk-check", response_model=AdminOrderRiskRead)
@limiter.limit(settings.rate_limit_courier_check)
@limiter.limit(settings.rate_limit_courier_check, key_func=courier_check_account_key)
async def admin_customer_risk_check(
    request: Request,
    db: DbSession,
    actor: CurrentUser,
    phone: Annotated[str, Query(min_length=1, max_length=40)],
    refresh: bool = Query(default=False),
) -> AdminOrderRiskRead:
    """Unified staff risk assessment: own-DB cross-store aggregates + courier signals."""
    del request
    return await order_risk_service.assess_phone_risk(
        db,
        phone,
        refresh_courier=refresh,
        actor=actor,
        include_raw_courier=True,
    )


@router.get("/wallet/by-phone", response_model=AdminCustomerWalletRead)
async def read_customer_wallet_by_phone(
    db: DbSession,
    phone: Annotated[str, Query(min_length=1, max_length=40)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> AdminCustomerWalletRead:
    return await customer_wallet_service.get_admin_customer_wallet_by_phone(
        db, phone, page=page, page_size=page_size
    )


@router.get("/{user_id}/wallet", response_model=AdminCustomerWalletRead)
async def read_customer_wallet(
    user_id: UUID,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> AdminCustomerWalletRead:
    return await customer_wallet_service.get_admin_customer_wallet(
        db, user_id, page=page, page_size=page_size
    )


@router.post(
    "/{user_id}/wallet/adjust",
    response_model=AdminCustomerWalletRead,
    dependencies=[Depends(require_module_access("orders", "write"))],
)
async def adjust_customer_wallet(
    user_id: UUID,
    db: DbSession,
    actor: CurrentUser,
    payload: AdminWalletAdjustmentWrite,
) -> AdminCustomerWalletRead:
    """Credit or debit a customer wallet with required reason and actor attribution."""
    return await customer_wallet_service.admin_adjust_customer_wallet(
        db, user_id=user_id, payload=payload, actor=actor
    )
