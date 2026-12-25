"""Admin dropshipping management endpoints (/api/v1/admin/dropshipping/*)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status

from app.api.deps import DbSession, RequireSuperadmin, no_store, require_module_access
from app.models.user import User
from app.schemas.dropship_admin_automation import (
    AutoSuspendEvaluateResponse,
    BulkPricingPreviewResponse,
    BulkPricingRuleRequest,
    BulkToggleDropshippingRequest,
    CatalogBatchApplyResponse,
    CatalogBatchListResponse,
    PayoutBatchImportPreviewResponse,
    PayoutBulkMarkPaidRequest,
    PayoutBulkMarkPaidResponse,
)
from app.schemas.dropshipper_hybrid import AdminPartner360Overview
from app.schemas.dropshipper_store import AdminStoreDiagnosticRead
from app.schemas.dropshipping import (
    AdminAutoForwardLockRequest,
    AdminDropshipperListResponse,
    AdminDropshipperPartnerRead,
    AdminDropshipperPayoutListResponse,
    AdminDropshipperTopupListResponse,
    AdminDropshipperWarningCreate,
    AdminDropshippingBadgesRead,
    AdminDropshippingOverview,
    AdminPayoutMarkPaidRequest,
    AdminPayoutRejectRequest,
    AdminPayoutRunOverviewRead,
    AdminReferralOverviewResponse,
    AdminRejectPartnerRequest,
    AdminSuspendPartnerRequest,
    AdminTopupApproveRequest,
    AdminTopupRejectRequest,
    AdminWalletAdjustRequest,
    DropshipperNidSignedUrlsRead,
    DropshipperPayoutRead,
    DropshipperProfileRead,
    DropshipperTopupRead,
    DropshipperWarningListResponse,
    DropshipperWarningRead,
    DropshippingSettingsRead,
    DropshippingSettingsUpdate,
    WalletReconciliationReportRead,
)
from app.services import (
    dropship_admin_automation_service,
    dropship_notification_service,
    dropship_referral_service,
    dropship_wallet_service,
    dropshipper_hybrid_service,
    dropshipper_store_service,
    dropshipping_service,
)

router = APIRouter(dependencies=[Depends(no_store)])

RequireDropshippingRead = Annotated[User, Depends(require_module_access("dropshipping", "read"))]
RequireDropshippingWrite = Annotated[User, Depends(require_module_access("dropshipping", "write"))]


@router.get("/badges", response_model=AdminDropshippingBadgesRead)
async def get_dropshipping_badges(
    db: DbSession,
    _actor: RequireDropshippingRead,
) -> AdminDropshippingBadgesRead:
    counts = await dropship_notification_service.get_admin_dropshipping_badges(db)
    return AdminDropshippingBadgesRead(**counts)


@router.get("/overview", response_model=AdminDropshippingOverview)
async def get_dropshipping_overview(
    db: DbSession,
    _actor: RequireDropshippingRead,
) -> AdminDropshippingOverview:
    return await dropshipping_service.admin_overview(db)


@router.get("/referrals", response_model=AdminReferralOverviewResponse)
async def get_admin_referrals(
    db: DbSession,
    _actor: RequireDropshippingRead,
    status_filter: str | None = Query(default=None, alias="status"),
    profile_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
) -> AdminReferralOverviewResponse:
    return await dropship_referral_service.get_admin_referral_overview(
        db, status_filter=status_filter, profile_id=profile_id, limit=limit
    )


@router.get("/store-diagnostic", response_model=AdminStoreDiagnosticRead)
async def get_dropshipping_store_diagnostic(
    db: DbSession,
    _actor: RequireDropshippingRead,
    slug: str | None = Query(default=None, max_length=80),
    profile_id: uuid.UUID | None = Query(default=None),
) -> AdminStoreDiagnosticRead:
    return await dropshipper_store_service.admin_store_diagnostic(
        db, slug=slug, profile_id=profile_id
    )


@router.get("/settings", response_model=DropshippingSettingsRead)
async def get_dropshipping_settings(
    db: DbSession,
    _actor: RequireDropshippingRead,
) -> DropshippingSettingsRead:
    return await dropshipping_service.get_settings(db)


@router.patch("/settings", response_model=DropshippingSettingsRead)
async def patch_dropshipping_settings(
    payload: DropshippingSettingsUpdate,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshippingSettingsRead:
    return await dropshipping_service.update_settings(db, payload, actor)


@router.get("/partners", response_model=AdminDropshipperListResponse)
async def list_dropshipping_partners(
    db: DbSession,
    _actor: RequireDropshippingRead,
    status: str | None = Query(default=None),
    tier: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> AdminDropshipperListResponse:
    return await dropshipping_service.admin_list_partners(
        db, status=status, tier=tier, q=q, page=page, page_size=page_size
    )


@router.get("/partners/{profile_id}", response_model=AdminDropshipperPartnerRead)
async def get_dropshipping_partner(
    profile_id: uuid.UUID,
    db: DbSession,
    _actor: RequireDropshippingRead,
) -> AdminDropshipperPartnerRead:
    return await dropshipping_service.admin_get_partner(db, profile_id)


@router.get("/partners/{profile_id}/nid-urls", response_model=DropshipperNidSignedUrlsRead)
async def get_dropshipping_partner_nid_urls(
    profile_id: uuid.UUID,
    request: Request,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshipperNidSignedUrlsRead:
    """Short-lived signed URLs (max 10 min) for partner NID docs (write-gated + audited)."""
    return await dropshipping_service.admin_get_partner_nid_signed_urls(
        db,
        profile_id,
        actor,
        api_base_url=str(request.base_url).rstrip("/"),
    )


@router.get("/partners/{profile_id}/overview", response_model=AdminPartner360Overview)
async def get_dropshipping_partner_overview(
    profile_id: uuid.UUID,
    db: DbSession,
    _actor: RequireDropshippingRead,
) -> AdminPartner360Overview:
    return await dropshipper_hybrid_service.admin_partner_360_overview(db, profile_id)


@router.post("/partners/{profile_id}/approve", response_model=AdminDropshipperPartnerRead)
async def approve_dropshipping_partner(
    profile_id: uuid.UUID,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> AdminDropshipperPartnerRead:
    return await dropshipping_service.admin_approve_partner(db, profile_id, actor)


@router.post("/partners/{profile_id}/reject", response_model=AdminDropshipperPartnerRead)
async def reject_dropshipping_partner(
    profile_id: uuid.UUID,
    payload: AdminRejectPartnerRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> AdminDropshipperPartnerRead:
    return await dropshipping_service.admin_reject_partner(db, profile_id, payload.reason, actor)


@router.post("/partners/{profile_id}/suspend", response_model=AdminDropshipperPartnerRead)
async def suspend_dropshipping_partner(
    profile_id: uuid.UUID,
    payload: AdminSuspendPartnerRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> AdminDropshipperPartnerRead:
    return await dropshipping_service.admin_suspend_partner(db, profile_id, payload.reason, actor)


@router.post("/partners/{profile_id}/reactivate", response_model=AdminDropshipperPartnerRead)
async def reactivate_dropshipping_partner(
    profile_id: uuid.UUID,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> AdminDropshipperPartnerRead:
    return await dropshipping_service.admin_reactivate_partner(db, profile_id, actor)


@router.post(
    "/partners/{profile_id}/auto-forward-lock",
    response_model=AdminDropshipperPartnerRead,
)
async def set_partner_auto_forward_lock(
    profile_id: uuid.UUID,
    payload: AdminAutoForwardLockRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> AdminDropshipperPartnerRead:
    return await dropshipping_service.admin_set_auto_forward_lock(
        db,
        profile_id,
        locked=payload.locked,
        reason=payload.reason,
        actor=actor,
    )


@router.post(
    "/partners/{profile_id}/warnings",
    response_model=DropshipperWarningRead,
    status_code=status.HTTP_201_CREATED,
)
async def send_partner_warning(
    profile_id: uuid.UUID,
    payload: AdminDropshipperWarningCreate,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshipperWarningRead:
    return await dropshipping_service.admin_send_partner_warning(
        db, profile_id, payload, admin_user=actor
    )


@router.get(
    "/partners/{profile_id}/warnings",
    response_model=DropshipperWarningListResponse,
)
async def list_partner_warnings(
    profile_id: uuid.UUID,
    db: DbSession,
    _actor: RequireDropshippingRead,
    limit: int = Query(50, ge=1, le=100),
) -> DropshipperWarningListResponse:
    return await dropshipping_service.admin_list_partner_warnings(db, profile_id, limit=limit)


# ---------------------------------------------------------------------------
# Phase 32: Payouts, Top-Ups & Superadmin Wallet Adjustments
# ---------------------------------------------------------------------------


@router.get("/payouts/overview", response_model=AdminPayoutRunOverviewRead)
async def admin_dropshipping_payouts_overview(
    db: DbSession,
    _actor: RequireDropshippingRead,
) -> AdminPayoutRunOverviewRead:
    return await dropship_wallet_service.admin_payouts_overview(db)


@router.post("/wallets/reconcile", response_model=WalletReconciliationReportRead)
async def admin_reconcile_dropshipping_wallets(
    db: DbSession,
    _actor: RequireDropshippingWrite,
) -> WalletReconciliationReportRead:
    return await dropship_wallet_service.reconcile_all_wallets(db, notify_on_mismatch=True)


@router.get("/payouts", response_model=AdminDropshipperPayoutListResponse)
async def admin_list_dropshipping_payouts(
    db: DbSession,
    _actor: RequireDropshippingRead,
    status: str | None = Query(default=None),
    scheduled_date: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> AdminDropshipperPayoutListResponse:
    return await dropship_wallet_service.admin_list_payouts(
        db, status=status, scheduled_date=scheduled_date, page=page, page_size=page_size
    )


@router.post("/payouts/{payout_id}/mark-paid", response_model=DropshipperPayoutRead)
async def admin_mark_dropshipping_payout_paid(
    payout_id: uuid.UUID,
    payload: AdminPayoutMarkPaidRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshipperPayoutRead:
    return await dropship_wallet_service.admin_mark_payout_paid(db, payout_id, payload, actor)


@router.post("/payouts/{payout_id}/reject", response_model=DropshipperPayoutRead)
async def admin_reject_dropshipping_payout(
    payout_id: uuid.UUID,
    payload: AdminPayoutRejectRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshipperPayoutRead:
    return await dropship_wallet_service.admin_reject_payout(db, payout_id, payload, actor)


@router.get("/topups", response_model=AdminDropshipperTopupListResponse)
async def admin_list_dropshipping_topups(
    db: DbSession,
    _actor: RequireDropshippingRead,
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> AdminDropshipperTopupListResponse:
    return await dropship_wallet_service.admin_list_topups(
        db, status=status, page=page, page_size=page_size
    )


@router.post("/topups/{topup_id}/approve", response_model=DropshipperTopupRead)
async def admin_approve_dropshipping_topup(
    topup_id: uuid.UUID,
    payload: AdminTopupApproveRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshipperTopupRead:
    return await dropship_wallet_service.admin_approve_topup(db, topup_id, payload, actor)


@router.post("/topups/{topup_id}/reject", response_model=DropshipperTopupRead)
async def admin_reject_dropshipping_topup(
    topup_id: uuid.UUID,
    payload: AdminTopupRejectRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshipperTopupRead:
    return await dropship_wallet_service.admin_reject_topup(db, topup_id, payload, actor)


@router.post("/wallets/{profile_id}/adjust", response_model=DropshipperProfileRead)
async def admin_adjust_dropshipper_wallet(
    profile_id: uuid.UUID,
    payload: AdminWalletAdjustRequest,
    db: DbSession,
    actor: RequireSuperadmin,
) -> DropshipperProfileRead:
    return await dropship_wallet_service.admin_adjust_wallet(db, profile_id, payload, actor)


# ---------------------------------------------------------------------------
# Phase 6A: Bulk Pricing Rules + Undo, Payout Batches (.xlsx) & Risk Automation
# ---------------------------------------------------------------------------


@router.post("/catalog/pricing-rules/preview", response_model=BulkPricingPreviewResponse)
async def admin_preview_bulk_pricing_rule(
    payload: BulkPricingRuleRequest,
    db: DbSession,
    _actor: RequireDropshippingWrite,
) -> BulkPricingPreviewResponse:
    return await dropship_admin_automation_service.preview_bulk_pricing_rule(db, payload)


@router.post("/catalog/pricing-rules/apply", response_model=CatalogBatchApplyResponse)
async def admin_apply_bulk_pricing_rule(
    payload: BulkPricingRuleRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> CatalogBatchApplyResponse:
    return await dropship_admin_automation_service.apply_bulk_pricing_rule(db, payload, actor)


@router.post("/catalog/bulk-toggle", response_model=CatalogBatchApplyResponse)
async def admin_bulk_toggle_dropshipping(
    payload: BulkToggleDropshippingRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> CatalogBatchApplyResponse:
    return await dropship_admin_automation_service.apply_bulk_toggle_dropshipping(
        db, payload, actor
    )


@router.get("/catalog/batches", response_model=CatalogBatchListResponse)
async def admin_list_catalog_change_batches(
    db: DbSession,
    _actor: RequireDropshippingRead,
    limit: int = Query(default=20, ge=1, le=50),
) -> CatalogBatchListResponse:
    return await dropship_admin_automation_service.list_catalog_batches(db, limit=limit)


@router.post("/catalog/batches/{batch_id}/undo", response_model=CatalogBatchApplyResponse)
async def admin_undo_catalog_change_batch(
    batch_id: uuid.UUID,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> CatalogBatchApplyResponse:
    return await dropship_admin_automation_service.undo_catalog_batch(db, batch_id, actor)


@router.get("/payouts/export.xlsx")
async def admin_export_payout_batch_xlsx(
    db: DbSession,
    _actor: RequireDropshippingRead,
    status: str = Query(default="pending"),
) -> Response:
    content = await dropship_admin_automation_service.export_pending_payouts_xlsx(
        db, status_filter=status
    )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="dropship-payouts-{status}.xlsx"'},
    )


@router.post("/payouts/bulk-paid/preview-xlsx", response_model=PayoutBatchImportPreviewResponse)
async def admin_preview_payout_batch_xlsx(
    db: DbSession,
    _actor: RequireDropshippingWrite,
    file: UploadFile = File(...),
) -> PayoutBatchImportPreviewResponse:
    raw = await file.read()
    return await dropship_admin_automation_service.preview_payout_batch_xlsx(db, raw)


@router.post("/payouts/bulk-paid", response_model=PayoutBulkMarkPaidResponse)
async def admin_bulk_mark_payouts_paid(
    payload: PayoutBulkMarkPaidRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> PayoutBulkMarkPaidResponse:
    return await dropship_admin_automation_service.bulk_mark_payouts_paid(db, payload.items, actor)


@router.post("/risk/evaluate-auto-suspend", response_model=AutoSuspendEvaluateResponse)
async def admin_evaluate_auto_suspend(
    db: DbSession,
    actor: RequireDropshippingWrite,
    dry_run: bool = Query(default=False),
) -> AutoSuspendEvaluateResponse:
    return await dropship_admin_automation_service.evaluate_auto_suspend_risk(
        db, actor=actor, dry_run=dry_run
    )
