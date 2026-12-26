"""Partner Storefront Builder Engine endpoints (/api/v1/dropshipper/store/builder/*)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request, status

from app.api.deps import (
    DbSession,
    RequireApprovedDropshipper,
    RequireEditor,
    RequireViewer,
    no_store,
)
from app.core.config import settings
from app.rate_limit import limiter
from app.schemas.dropshipper_funnel import (
    FunnelCreateRequest,
    FunnelListResponse,
    FunnelRead,
    FunnelUpdateRequest,
    StorefrontNewsletterSubscriberListResponse,
)
from app.services import dropshipper_funnel_service as funnel_svc
from app.services import storefront_domain_service as domain_svc
from app.services import storefront_engine_service as svc
from app.services import storefront_grace_service as grace_svc
from app.services import storefront_pages_service as pages_svc
from app.services.storefront_engine_service import (
    ApplyTemplateRequest,
    DraftSaveRequest,
    PublishDraftRequest,
    StoreTemplateRead,
    StoreVersionDetailRead,
    StoreVersionSummaryRead,
)

router = APIRouter(dependencies=[Depends(no_store)])


@router.get("/store/builder/registry")
async def get_builder_section_registry(
    user: RequireApprovedDropshipper,
) -> dict[str, list[dict[str, Any]]]:
    del user
    return {"sections": svc.get_section_registry_metadata()}


@router.get("/store/builder/templates", response_model=list[StoreTemplateRead])
async def list_builder_templates(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> list[StoreTemplateRead]:
    return await svc.list_templates(db, user)


@router.get("/store/builder/draft", response_model=StoreVersionDetailRead)
async def get_builder_draft(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await svc.get_draft(db, user)


@router.put("/store/builder/draft", response_model=StoreVersionDetailRead)
async def save_builder_draft(
    payload: DraftSaveRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await svc.save_draft(db, user, payload)


@router.delete("/store/builder/draft")
async def discard_builder_draft(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> dict[str, bool]:
    return await svc.discard_draft(db, user)


@router.post("/store/builder/publish", response_model=StoreVersionDetailRead)
async def publish_builder_draft(
    payload: PublishDraftRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await svc.publish_draft(db, user, note=payload.note)


@router.post("/store/builder/apply-template", response_model=StoreVersionDetailRead)
async def apply_builder_template(
    payload: ApplyTemplateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await svc.apply_template(db, user, payload.template_key)


@router.get("/store/builder/versions", response_model=list[StoreVersionSummaryRead])
async def list_builder_versions(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> list[StoreVersionSummaryRead]:
    return await svc.list_versions(db, user)


@router.post(
    "/store/builder/versions/{version_id}/restore",
    response_model=StoreVersionDetailRead,
)
async def restore_builder_version(
    version_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await svc.restore_version_as_draft(db, user, version_id)


@router.post("/store/builder/preview-token")
async def create_builder_preview_token(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> dict[str, Any]:
    return await svc.create_draft_preview_token(db, user)


@router.post("/store/builder/reset-defaults", response_model=StoreVersionDetailRead)
async def reset_builder_to_defaults(
    payload: svc.ResetTemplateDefaultsRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await svc.reset_draft_to_template_defaults(db, user, payload)


@router.get("/store/builder/templates/{template_key}/demo")
async def get_builder_template_demo(
    template_key: str,
    user: RequireApprovedDropshipper,
) -> dict[str, Any]:
    del user
    return svc.get_template_demo_preview(template_key)


@router.post(
    "/store/builder/pages",
    response_model=StoreVersionDetailRead,
)
async def create_builder_custom_page(
    payload: pages_svc.CustomPageCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await pages_svc.create_custom_page(db, user, payload)


@router.delete(
    "/store/builder/pages/{page_key}",
    response_model=StoreVersionDetailRead,
)
async def delete_builder_custom_page(
    page_key: str,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StoreVersionDetailRead:
    return await pages_svc.delete_custom_page(db, user, page_key)


@router.get(
    "/store/builder/link-targets",
    response_model=list[pages_svc.LinkTargetItem],
)
async def list_builder_link_targets(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> list[pages_svc.LinkTargetItem]:
    return await pages_svc.list_link_targets(db, user)


@router.get(
    "/store/inquiries",
    response_model=list[pages_svc.StorefrontInquiryRead],
)
async def list_partner_store_inquiries(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> list[pages_svc.StorefrontInquiryRead]:
    return await pages_svc.list_partner_inquiries(db, user)


@router.patch(
    "/store/inquiries/{inquiry_id}/read",
    response_model=pages_svc.StorefrontInquiryRead,
)
async def mark_partner_store_inquiry_read(
    inquiry_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> pages_svc.StorefrontInquiryRead:
    return await pages_svc.mark_partner_inquiry_read(db, user, inquiry_id)


@router.get(
    "/store/builder/grace-status",
    response_model=grace_svc.PartnerGraceStatusRead,
)
async def get_partner_builder_grace_status(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> grace_svc.PartnerGraceStatusRead:
    return await grace_svc.get_partner_grace_status(db, user)


@router.get("/store/funnels", response_model=FunnelListResponse)
async def list_partner_funnels(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> FunnelListResponse:
    return await funnel_svc.list_funnels(db, user.id)


@router.post("/store/funnels", response_model=FunnelRead, status_code=status.HTTP_201_CREATED)
async def create_partner_funnel(
    payload: FunnelCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> FunnelRead:
    return await funnel_svc.create_funnel(db, user.id, payload)


@router.get("/store/funnels/{funnel_id}", response_model=FunnelRead)
async def get_partner_funnel(
    funnel_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> FunnelRead:
    return await funnel_svc.get_funnel(db, user.id, funnel_id)


@router.patch("/store/funnels/{funnel_id}", response_model=FunnelRead)
async def update_partner_funnel(
    funnel_id: uuid.UUID,
    payload: FunnelUpdateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> FunnelRead:
    return await funnel_svc.update_funnel(db, user.id, funnel_id, payload)


@router.delete("/store/funnels/{funnel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_partner_funnel(
    funnel_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> None:
    await funnel_svc.delete_funnel(db, user.id, funnel_id)


@router.get(
    "/store/newsletter-subscribers",
    response_model=StorefrontNewsletterSubscriberListResponse,
)
async def list_partner_newsletter_subscribers(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StorefrontNewsletterSubscriberListResponse:
    return await funnel_svc.list_newsletter_subscribers(db, user.id)


@router.get(
    "/store/domains",
    response_model=list[domain_svc.CustomDomainRead],
)
async def list_partner_custom_domains(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> list[domain_svc.CustomDomainRead]:
    return await domain_svc.list_partner_domains(db, user)


@router.post(
    "/store/domains",
    response_model=domain_svc.CustomDomainRead,
)
@limiter.limit(settings.rate_limit_domain_writes)
async def add_partner_custom_domain(
    request: Request,
    payload: domain_svc.CustomDomainCreateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> domain_svc.CustomDomainRead:
    del request
    return await domain_svc.add_partner_domain(db, user, payload)


@router.post(
    "/store/domains/{domain_id}/check",
    response_model=domain_svc.CustomDomainRead,
)
@limiter.limit(settings.rate_limit_domain_check)
async def check_partner_custom_domain(
    request: Request,
    domain_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> domain_svc.CustomDomainRead:
    del request
    return await domain_svc.check_partner_domain_now(db, user, domain_id)


@router.post(
    "/store/domains/{domain_id}/primary",
    response_model=domain_svc.CustomDomainRead,
)
@limiter.limit(settings.rate_limit_domain_writes)
async def set_partner_primary_custom_domain(
    request: Request,
    domain_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> domain_svc.CustomDomainRead:
    del request
    return await domain_svc.set_partner_primary_domain(db, user, domain_id)


@router.delete("/store/domains/{domain_id}")
@limiter.limit(settings.rate_limit_domain_writes)
async def remove_partner_custom_domain(
    request: Request,
    domain_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> dict[str, bool]:
    del request
    return await domain_svc.remove_partner_domain(db, user, domain_id)


admin_router = APIRouter(dependencies=[Depends(no_store)])


@admin_router.get(
    "/dropshippers/{dropshipper_id}/storefront-status",
    response_model=grace_svc.AdminPartnerStorefrontStatusRead,
)
async def admin_get_partner_storefront_status(
    dropshipper_id: uuid.UUID,
    db: DbSession,
    _admin_user: RequireViewer,
) -> grace_svc.AdminPartnerStorefrontStatusRead:
    return await grace_svc.get_admin_partner_storefront_status(db, dropshipper_id)


@admin_router.post(
    "/dropshippers/{dropshipper_id}/storefront-grace",
    response_model=grace_svc.AdminPartnerStorefrontStatusRead,
)
async def admin_override_partner_storefront_grace(
    dropshipper_id: uuid.UUID,
    payload: grace_svc.AdminGraceOverrideRequest,
    db: DbSession,
    admin_user: RequireEditor,
) -> grace_svc.AdminPartnerStorefrontStatusRead:
    return await grace_svc.admin_override_storefront_grace(db, admin_user, dropshipper_id, payload)


@admin_router.get(
    "/dropshippers/{dropshipper_id}/domains",
    response_model=list[domain_svc.CustomDomainRead],
)
async def admin_list_partner_custom_domains(
    dropshipper_id: uuid.UUID,
    db: DbSession,
    _admin_user: RequireViewer,
) -> list[domain_svc.CustomDomainRead]:
    return await domain_svc.admin_list_partner_domains(db, dropshipper_id)


@admin_router.post(
    "/dropshippers/{dropshipper_id}/domains",
    response_model=domain_svc.CustomDomainRead,
)
async def admin_add_partner_custom_domain(
    dropshipper_id: uuid.UUID,
    payload: domain_svc.AdminCustomDomainCreateRequest,
    db: DbSession,
    admin_user: RequireEditor,
) -> domain_svc.CustomDomainRead:
    return await domain_svc.admin_add_partner_domain(db, admin_user, dropshipper_id, payload)


@admin_router.post(
    "/dropshippers/{dropshipper_id}/domains/{domain_id}/check",
    response_model=domain_svc.CustomDomainRead,
)
async def admin_check_partner_custom_domain(
    dropshipper_id: uuid.UUID,
    domain_id: uuid.UUID,
    db: DbSession,
    admin_user: RequireEditor,
) -> domain_svc.CustomDomainRead:
    return await domain_svc.admin_check_partner_domain(db, admin_user, dropshipper_id, domain_id)


@admin_router.post(
    "/dropshippers/{dropshipper_id}/domains/{domain_id}/primary",
    response_model=domain_svc.CustomDomainRead,
)
async def admin_set_partner_primary_custom_domain(
    dropshipper_id: uuid.UUID,
    domain_id: uuid.UUID,
    db: DbSession,
    admin_user: RequireEditor,
) -> domain_svc.CustomDomainRead:
    return await domain_svc.admin_set_partner_primary_domain(
        db, admin_user, dropshipper_id, domain_id
    )


@admin_router.delete("/dropshippers/{dropshipper_id}/domains/{domain_id}")
async def admin_remove_partner_custom_domain(
    dropshipper_id: uuid.UUID,
    domain_id: uuid.UUID,
    db: DbSession,
    admin_user: RequireEditor,
) -> dict[str, bool]:
    return await domain_svc.admin_remove_partner_domain(db, admin_user, dropshipper_id, domain_id)
