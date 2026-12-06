"""Phase 9 (F4) admin & partner endpoints for Verified badge and warranty claims."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    DbSession,
    RequireApprovedDropshipper,
    RequireEditor,
    RequireViewer,
    no_store,
)
from app.services import warranty_service
from app.services.warranty_service import (
    AdminProductVerificationWarrantyPatch,
    AdminProductVerificationWarrantyRead,
    AdminWarrantyClaimDecisionRequest,
    PartnerWarrantyClaimForwardRequest,
    ProductClaimRateRow,
    WarrantyClaimListResponse,
    WarrantyClaimRead,
)

admin_router = APIRouter(dependencies=[Depends(no_store)])
partner_router = APIRouter(dependencies=[Depends(no_store)])


@admin_router.patch(
    "/products/{product_id}/verification-warranty",
    response_model=AdminProductVerificationWarrantyRead,
)
async def admin_update_product_verification_warranty(
    product_id: uuid.UUID,
    payload: AdminProductVerificationWarrantyPatch,
    db: DbSession,
    admin_user: RequireEditor,
) -> AdminProductVerificationWarrantyRead:
    return await warranty_service.update_product_verification_warranty(
        db, admin_user, product_id, payload
    )


@admin_router.get("/warranty-claims", response_model=WarrantyClaimListResponse)
async def admin_list_warranty_claims(
    db: DbSession,
    _admin_user: RequireViewer,
    status_filter: str | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> WarrantyClaimListResponse:
    return await warranty_service.list_admin_warranty_claims(
        db, status_filter=status_filter, page=page, page_size=page_size
    )


@admin_router.patch(
    "/warranty-claims/{claim_id}/decision",
    response_model=WarrantyClaimRead,
)
async def admin_decide_warranty_claim(
    claim_id: uuid.UUID,
    payload: AdminWarrantyClaimDecisionRequest,
    db: DbSession,
    admin_user: RequireEditor,
) -> WarrantyClaimRead:
    return await warranty_service.decide_admin_warranty_claim(
        db, admin_user, claim_id, payload
    )


@admin_router.get("/warranty-claims/report", response_model=list[ProductClaimRateRow])
async def admin_warranty_claim_rate_report(
    db: DbSession,
    _admin_user: RequireViewer,
) -> list[ProductClaimRateRow]:
    return await warranty_service.get_warranty_claim_rate_report(db)


@partner_router.get("/warranty-claims", response_model=WarrantyClaimListResponse)
async def partner_list_warranty_claims(
    db: DbSession,
    user: RequireApprovedDropshipper,
    status_filter: str | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> WarrantyClaimListResponse:
    return await warranty_service.list_partner_warranty_claims(
        db, user, status_filter=status_filter, page=page, page_size=page_size
    )


@partner_router.post(
    "/warranty-claims/{claim_id}/forward",
    response_model=WarrantyClaimRead,
)
async def partner_forward_warranty_claim(
    claim_id: uuid.UUID,
    payload: PartnerWarrantyClaimForwardRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> WarrantyClaimRead:
    return await warranty_service.forward_partner_warranty_claim(
        db, user, claim_id, payload
    )
