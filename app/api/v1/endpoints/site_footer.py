from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile, status

from app.api.deps import CurrentUser, DbSession, no_store, require_module_for_method
from app.core.config import settings
from app.rate_limit import limiter
from app.schemas.cms_builder import CmsRevisionSummary, DraftEnvelopeResponse, PublishNoteRequest
from app.schemas.site_footer import FooterAdmin, FooterPublic, FooterWrite, ImageUploaded
from app.services import (
    cms_builder_service,
    public_cache,
    site_dropship_menu_service,
    site_footer_service,
)
from app.services.site_dropship_menu_service import (
    AddDropshippingLinkRequest,
    FooterDropshippingLinkResult,
    UndoDropshippingLinkRequest,
)

public_router = APIRouter()
admin_router = APIRouter(
    dependencies=[Depends(require_module_for_method("cms")), Depends(no_store)]
)


@public_router.get("", response_model=FooterPublic)
async def read_footer(db: DbSession) -> Response:
    """The storefront footer. Cached in Redis for 60s and invalidated on admin writes."""
    return await public_cache.cached_json_response(
        public_cache.SITE_FOOTER_KEY,
        lambda: site_footer_service.public_view(db),
    )


@admin_router.get("", response_model=FooterAdmin)
async def read_footer_admin(db: DbSession) -> FooterAdmin:
    return await site_footer_service.admin_view(db)


@admin_router.post("/add-dropshipping-link", response_model=FooterDropshippingLinkResult)
@limiter.limit(settings.rate_limit_product_writes)
async def add_dropshipping_link_footer(
    request: Request,
    db: DbSession,
    actor: CurrentUser,
    payload: AddDropshippingLinkRequest | None = None,
) -> FooterDropshippingLinkResult:
    """Idempotently append /dropshipping to the footer without altering saved sections/links."""
    del request
    label = payload.label if payload is not None else "Dropshipping"
    return await site_dropship_menu_service.add_to_footer(db, actor=actor, label=label)


@admin_router.post("/undo-dropshipping-link", response_model=FooterAdmin)
@limiter.limit(settings.rate_limit_product_writes)
async def undo_dropshipping_link_footer(
    request: Request,
    db: DbSession,
    actor: CurrentUser,
    payload: UndoDropshippingLinkRequest | None = None,
) -> FooterAdmin:
    """Undo the one-click Dropshipping link addition in the footer."""
    del request
    restore_default = payload.restore_default if payload is not None else False
    return await site_dropship_menu_service.undo_footer(
        db, actor=actor, restore_default=restore_default
    )


@admin_router.put("", response_model=FooterAdmin)
async def update_footer(db: DbSession, actor: CurrentUser, payload: FooterWrite) -> FooterAdmin:
    result = await site_footer_service.update(db, payload)
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_FOOTER,
        status="published",
        payload=payload.model_dump(mode="json"),
        note="Published footer update",
        actor_id=actor.id,
    )
    await public_cache.invalidate_site_footer()
    return result


@admin_router.get("/draft", response_model=DraftEnvelopeResponse)
async def read_footer_draft(db: DbSession) -> DraftEnvelopeResponse:
    return await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_FOOTER)


@admin_router.put("/draft", response_model=DraftEnvelopeResponse)
async def save_footer_draft(
    db: DbSession, actor: CurrentUser, payload: FooterWrite
) -> DraftEnvelopeResponse:
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_FOOTER,
        status="draft",
        payload=payload.model_dump(mode="json"),
        note="Saved footer draft",
        actor_id=actor.id,
    )
    return await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_FOOTER)


@admin_router.post("/publish", response_model=FooterAdmin)
async def publish_footer(
    db: DbSession,
    actor: CurrentUser,
    payload: FooterWrite | None = None,
) -> FooterAdmin:
    if payload is None:
        env = await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_FOOTER)
        if not env.draft:
            return await site_footer_service.admin_view(db)
        payload = FooterWrite.model_validate(env.draft)
    result = await site_footer_service.update(db, payload)
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_FOOTER,
        status="published",
        payload=payload.model_dump(mode="json"),
        note="Published footer",
        actor_id=actor.id,
    )
    await public_cache.invalidate_site_footer()
    return result


@admin_router.get("/revisions", response_model=list[CmsRevisionSummary])
async def list_footer_revisions(db: DbSession) -> list[CmsRevisionSummary]:
    return await cms_builder_service.list_revisions(db, cms_builder_service.TARGET_FOOTER)


@admin_router.post("/revisions/{revision_id}/restore", response_model=DraftEnvelopeResponse)
async def restore_footer_revision(
    revision_id: UUID,
    db: DbSession,
    actor: CurrentUser,
    body: PublishNoteRequest | None = None,
) -> DraftEnvelopeResponse:
    rev = await cms_builder_service.get_revision_or_404(
        db, cms_builder_service.TARGET_FOOTER, revision_id
    )
    note = (body.note if body else "") or (
        f"Restored footer revision v{rev.version_number} into draft"
    )
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_FOOTER,
        status="draft",
        payload=rev.payload,
        note=note,
        actor_id=actor.id,
    )
    return await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_FOOTER)


@admin_router.delete("", response_model=FooterAdmin)
async def reset_footer(db: DbSession) -> FooterAdmin:
    """Restore the built-in defaults (removes the saved footer)."""
    result = await site_footer_service.reset(db)
    await public_cache.invalidate_site_footer()
    return result


@admin_router.post("/logo", response_model=ImageUploaded, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_product_writes)
async def upload_footer_logo(
    request: Request, image: Annotated[UploadFile, File()]
) -> ImageUploaded:
    """Store one footer logo. Save the footer with the returned `url` as `logo_src`."""
    del request
    return ImageUploaded(url=await site_footer_service.upload_logo(image))
