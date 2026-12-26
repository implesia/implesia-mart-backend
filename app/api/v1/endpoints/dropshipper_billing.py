"""Phase 39 public pricing, partner billing & admin plan management endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status

from app.api.deps import (
    DbSession,
    RequireApprovedDropshipper,
    no_store,
    require_module_access,
)
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.models.dropshipping import DropshipperProfile
from app.models.user import User
from app.rate_limit import limiter
from app.schemas.dropshipper_subscription import (
    AdminDropshipperPlanUpdate,
    AdminGrantSubscriptionRequest,
    AdminPlanPaymentReviewRequest,
    AutoRenewUpdateRequest,
    DropshipperPlanListResponse,
    DropshipperPlanRead,
    EffectivePlanResponse,
    ManualPlanPaymentCreateRequest,
    PartnerHistoryResponse,
    PlanPaymentRequestListResponse,
    PlanPaymentRequestRead,
    SubscribeWalletRequest,
    UpgradeQuoteResponse,
)
from app.schemas.dropshipping import (
    PublicCatalogPreviewResponse,
    PublicDropshippingSettingsRead,
)
from app.services import dropship_subscription_service, dropshipping_service, public_cache

RequireDropshippingRead = Annotated[User, Depends(require_module_access("dropshipping", "read"))]
RequireDropshippingWrite = Annotated[User, Depends(require_module_access("dropshipping", "write"))]

# ---------------------------------------------------------------------------
# Public Pricing & Settings Endpoints (/api/v1/public/dropshipping/*)
# ---------------------------------------------------------------------------

public_router = APIRouter()


@public_router.get("/plans", response_model=DropshipperPlanListResponse)
@limiter.limit(settings.rate_limit_default)
async def list_public_dropshipping_plans(request: Request, db: DbSession) -> Response:
    """Active public SaaS plans ordered by sort_order, cached 60s in Redis."""
    del request
    return await public_cache.cached_json_response(
        public_cache.DROPSHIPPING_PLANS_KEY,
        lambda: dropship_subscription_service.list_public_plans(db),
    )


@public_router.get("/settings", response_model=PublicDropshippingSettingsRead)
@limiter.limit(settings.rate_limit_default)
async def get_public_dropshipping_settings(
    request: Request,
    db: DbSession,
) -> Response:
    """Publicly safe dropshipping settings (unlock days, min withdrawal, payout methods)."""
    del request
    return await public_cache.cached_json_response(
        public_cache.DROPSHIPPING_SETTINGS_KEY,
        lambda: dropshipping_service.get_public_settings(db),
    )


@public_router.get("/catalog-preview", response_model=PublicCatalogPreviewResponse)
@limiter.limit(settings.rate_limit_default)
async def get_public_dropshipping_catalog_preview(
    request: Request,
    db: DbSession,
    limit: int = Query(default=6, ge=1, le=12),
) -> Response:
    """Publicly safe catalog preview: title, image, retail price & estimated profit range."""
    del request
    cache_key = f"{public_cache.DROPSHIPPING_CATALOG_PREVIEW_KEY}:{limit}"
    return await public_cache.cached_json_response(
        cache_key,
        lambda: dropshipping_service.list_public_catalog_preview(db, limit=limit),
    )


# ---------------------------------------------------------------------------
# Partner Billing Endpoints (/api/v1/dropshipper/billing/*)
# ---------------------------------------------------------------------------

partner_router = APIRouter(dependencies=[Depends(no_store)])


@partner_router.get("/plans", response_model=DropshipperPlanListResponse)
async def partner_list_plans(
    db: DbSession,
    _user: RequireApprovedDropshipper,
) -> DropshipperPlanListResponse:
    return await dropship_subscription_service.list_public_plans(db)


@partner_router.get("/upgrade-quote", response_model=UpgradeQuoteResponse)
async def partner_upgrade_quote(
    db: DbSession,
    user: RequireApprovedDropshipper,
    plan_id: uuid.UUID = Query(...),
    billing_cycle: str = Query(default="monthly", pattern="^(monthly|yearly)$"),
) -> UpgradeQuoteResponse:
    return await dropship_subscription_service.get_upgrade_quote(
        db, user, plan_id=plan_id, billing_cycle=billing_cycle
    )


@partner_router.get("/subscription", response_model=EffectivePlanResponse)
async def partner_get_subscription(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> EffectivePlanResponse:
    return await dropship_subscription_service.resolve_effective_plan(db, user.id)


@partner_router.get("/history", response_model=PartnerHistoryResponse)
async def partner_get_billing_history(
    db: DbSession,
    user: RequireApprovedDropshipper,
    event_type: str | None = Query(default=None),
) -> PartnerHistoryResponse:
    from app.services import dropshipper_portal_ux_service as ux_service

    history = await dropship_subscription_service.get_partner_history_response(
        db, dropshipper_id=user.id, event_type=event_type
    )
    billing = await ux_service.get_partner_billing_history(db, user)
    history.items = [it.model_dump(mode="json") for it in billing.items]
    history.total = billing.total
    return history


@partner_router.post("/subscribe-wallet", response_model=EffectivePlanResponse)
async def partner_subscribe_wallet(
    payload: SubscribeWalletRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> EffectivePlanResponse:
    return await dropship_subscription_service.subscribe_with_wallet(
        db, user, payload, idempotency_key=idempotency_key
    )


@partner_router.post(
    "/manual-payment",
    response_model=PlanPaymentRequestRead,
    status_code=status.HTTP_201_CREATED,
)
async def partner_create_manual_payment(
    payload: ManualPlanPaymentCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PlanPaymentRequestRead:
    return await dropship_subscription_service.create_manual_payment_request(
        db, user, payload, idempotency_key=idempotency_key
    )


@partner_router.get("/manual-payments", response_model=PlanPaymentRequestListResponse)
async def partner_list_manual_payments(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> PlanPaymentRequestListResponse:
    return await dropship_subscription_service.list_my_manual_payments(db, user)


@partner_router.patch("/auto-renew", response_model=EffectivePlanResponse)
async def partner_update_auto_renew(
    payload: AutoRenewUpdateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> EffectivePlanResponse:
    return await dropship_subscription_service.update_auto_renew(db, user, payload.auto_renew)


# ---------------------------------------------------------------------------
# Admin Plan & Payment Review Endpoints (/api/v1/admin/dropshipping/*)
# ---------------------------------------------------------------------------

admin_router = APIRouter(dependencies=[Depends(no_store)])


@admin_router.get("/plans", response_model=DropshipperPlanListResponse)
async def admin_list_plans(
    db: DbSession,
    _actor: RequireDropshippingRead,
) -> DropshipperPlanListResponse:
    return await dropship_subscription_service.list_admin_plans(db)


@admin_router.patch("/plans/{plan_id}", response_model=DropshipperPlanRead)
async def admin_update_plan(
    plan_id: uuid.UUID,
    payload: AdminDropshipperPlanUpdate,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> DropshipperPlanRead:
    return await dropship_subscription_service.admin_update_plan(db, plan_id, payload, actor)


@admin_router.get("/plan-payments", response_model=PlanPaymentRequestListResponse)
async def admin_list_plan_payments(
    db: DbSession,
    _actor: RequireDropshippingRead,
    status_filter: str | None = Query(default=None, alias="status"),
) -> PlanPaymentRequestListResponse:
    return await dropship_subscription_service.admin_list_plan_payments(
        db, status_filter=status_filter
    )


@admin_router.post(
    "/plan-payments/{payment_id}/approve",
    response_model=PlanPaymentRequestRead,
)
async def admin_approve_plan_payment(
    payment_id: uuid.UUID,
    payload: AdminPlanPaymentReviewRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> PlanPaymentRequestRead:
    return await dropship_subscription_service.admin_approve_plan_payment(
        db, payment_id, actor, admin_note=payload.admin_note
    )


@admin_router.post(
    "/plan-payments/{payment_id}/reject",
    response_model=PlanPaymentRequestRead,
)
async def admin_reject_plan_payment(
    payment_id: uuid.UUID,
    payload: AdminPlanPaymentReviewRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> PlanPaymentRequestRead:
    return await dropship_subscription_service.admin_reject_plan_payment(
        db, payment_id, actor, admin_note=payload.admin_note
    )


@admin_router.get("/partners/{profile_id}/history", response_model=PartnerHistoryResponse)
async def admin_get_partner_history(
    profile_id: uuid.UUID,
    db: DbSession,
    _actor: RequireDropshippingRead,
    event_type: str | None = Query(default=None),
) -> PartnerHistoryResponse:
    profile = await db.get(DropshipperProfile, profile_id)
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")
    return await dropship_subscription_service.get_partner_history_response(
        db, dropshipper_id=profile.user_id, event_type=event_type
    )


@admin_router.post(
    "/partners/{profile_id}/subscription/grant",
    response_model=EffectivePlanResponse,
)
async def admin_grant_partner_subscription(
    profile_id: uuid.UUID,
    payload: AdminGrantSubscriptionRequest,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> EffectivePlanResponse:
    return await dropship_subscription_service.admin_grant_subscription(
        db, profile_id=profile_id, payload=payload, actor=actor
    )
