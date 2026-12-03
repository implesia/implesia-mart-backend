"""Partner-owned Phase 4B Dropshipper Portal UX endpoints (/api/v1/dropshipper/*)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.models.user import User
from app.schemas.dropshipper_portal_ux import (
    BulkAddCatalogPayload,
    BulkAddCatalogResponse,
    BulkConfirmOrdersPayload,
    BulkConfirmOrdersResponse,
    OnboardingChecklistResponse,
    PartnerBillingHistoryResponse,
    PayoutAccountChangeCreate,
    PayoutAccountChangeListResponse,
    PayoutAccountChangeRead,
)
from app.services import dropshipper_portal_ux_service as ux_service

router = APIRouter()

CurrentPartner = Annotated[User, Depends(get_current_user)]
DbSession = Annotated[AsyncSession, Depends(get_db)]


@router.get("/onboarding", response_model=OnboardingChecklistResponse)
async def get_onboarding(user: CurrentPartner, db: DbSession) -> OnboardingChecklistResponse:
    return await ux_service.get_onboarding_checklist(db, user)


@router.post("/onboarding/dismiss", response_model=OnboardingChecklistResponse)
async def dismiss_onboarding(user: CurrentPartner, db: DbSession) -> OnboardingChecklistResponse:
    return await ux_service.dismiss_onboarding(db, user)


@router.post("/onboarding/mark-shared", response_model=OnboardingChecklistResponse)
async def mark_shared(user: CurrentPartner, db: DbSession) -> OnboardingChecklistResponse:
    return await ux_service.mark_store_shared(db, user)


@router.post("/catalog/bulk-add", response_model=BulkAddCatalogResponse)
async def bulk_add_catalog(
    payload: BulkAddCatalogPayload, user: CurrentPartner, db: DbSession
) -> BulkAddCatalogResponse:
    return await ux_service.bulk_add_catalog_products(db, user, payload.product_ids)


@router.post("/orders/bulk-confirm", response_model=BulkConfirmOrdersResponse)
async def bulk_confirm_orders(
    payload: BulkConfirmOrdersPayload,
    background: BackgroundTasks,
    user: CurrentPartner,
    db: DbSession,
) -> BulkConfirmOrdersResponse:
    return await ux_service.bulk_confirm_orders(
        db, user, payload.order_numbers, background=background
    )


@router.get("/billing/history", response_model=PartnerBillingHistoryResponse)
async def get_billing_history(user: CurrentPartner, db: DbSession) -> PartnerBillingHistoryResponse:
    return await ux_service.get_partner_billing_history(db, user)


@router.get("/wallet/payout-account-change", response_model=PayoutAccountChangeListResponse)
async def list_payout_account_changes(
    user: CurrentPartner, db: DbSession
) -> PayoutAccountChangeListResponse:
    return await ux_service.list_payout_account_change_requests(db, user)


@router.post("/wallet/payout-account-change", response_model=PayoutAccountChangeRead)
async def submit_payout_account_change(
    payload: PayoutAccountChangeCreate, user: CurrentPartner, db: DbSession
) -> PayoutAccountChangeRead:
    return await ux_service.create_payout_account_change_request(db, user, payload)
