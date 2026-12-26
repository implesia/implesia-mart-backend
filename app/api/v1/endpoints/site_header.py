from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile, status

from app.api.deps import CurrentUser, DbSession, no_store, require_module_for_method
from app.core.config import settings
from app.rate_limit import limiter
from app.schemas.cms_builder import CmsRevisionSummary, DraftEnvelopeResponse, PublishNoteRequest
from app.schemas.site_footer import ImageUploaded
from app.schemas.site_header import HeaderAdmin, HeaderPublic, HeaderWrite
from app.services import (
    cms_builder_service,
    public_cache,
    site_dropship_menu_service,
    site_header_service,
)
from app.services.site_dropship_menu_service import (
    AddDropshippingLinkRequest,
    DropshippingMenuStatus,
    HeaderDropshippingLinkResult,
    UndoDropshippingLinkRequest,
)

public_router = APIRouter()
admin_router = APIRouter(
    dependencies=[Depends(require_module_for_method("cms")), Depends(no_store)]
)


@public_router.get("", response_model=HeaderPublic)
async def read_header(db: DbSession) -> Response:
    """The storefront top menu and logo. Cached in Redis for 60s and invalidated on admin writes."""
    return await public_cache.cached_json_response(
        public_cache.SITE_HEADER_KEY,
        lambda: site_header_service.public_view(db),
    )


@admin_router.get("", response_model=HeaderAdmin)
async def read_header_admin(db: DbSession) -> HeaderAdmin:
    return await site_header_service.admin_view(db)


@admin_router.get("/dropshipping-status", response_model=DropshippingMenuStatus)
async def read_dropshipping_menu_status(db: DbSession) -> DropshippingMenuStatus:
    """Report whether /dropshipping exists in the saved header/mobile and footer menus."""
    return await site_dropship_menu_service.get_menu_status(db)


@admin_router.post("/add-dropshipping-link", response_model=HeaderDropshippingLinkResult)
@limiter.limit(settings.rate_limit_product_writes)
async def add_dropshipping_link_header(
    request: Request,
    db: DbSession,
    actor: CurrentUser,
    payload: AddDropshippingLinkRequest | None = None,
) -> HeaderDropshippingLinkResult:
    """Idempotently append /dropshipping to the header & mobile menu (append-only)."""
    del request
    label = payload.label if payload is not None else "Dropshipping"
    return await site_dropship_menu_service.add_to_header(db, actor=actor, label=label)


@admin_router.post("/undo-dropshipping-link", response_model=HeaderAdmin)
@limiter.limit(settings.rate_limit_product_writes)
async def undo_dropshipping_link_header(
    request: Request,
    db: DbSession,
    actor: CurrentUser,
    payload: UndoDropshippingLinkRequest | None = None,
) -> HeaderAdmin:
    """Undo the one-click Dropshipping link addition in the header & mobile menu."""
    del request
    restore_default = payload.restore_default if payload is not None else False
    return await site_dropship_menu_service.undo_header(
        db, actor=actor, restore_default=restore_default
    )


@admin_router.put("", response_model=HeaderAdmin)
async def update_header(db: DbSession, actor: CurrentUser, payload: HeaderWrite) -> HeaderAdmin:
    result = await site_header_service.update(db, payload)
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_HEADER,
        status="published",
        payload=payload.model_dump(mode="json"),
        note="Published header update",
        actor_id=actor.id,
    )
    await public_cache.invalidate_site_header()
    return result


@admin_router.get("/draft", response_model=DraftEnvelopeResponse)
async def read_header_draft(db: DbSession) -> DraftEnvelopeResponse:
    return await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_HEADER)


@admin_router.put("/draft", response_model=DraftEnvelopeResponse)
async def save_header_draft(
    db: DbSession, actor: CurrentUser, payload: HeaderWrite
) -> DraftEnvelopeResponse:
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_HEADER,
        status="draft",
        payload=payload.model_dump(mode="json"),
        note="Saved header draft",
        actor_id=actor.id,
    )
    return await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_HEADER)


@admin_router.post("/publish", response_model=HeaderAdmin)
async def publish_header(
    db: DbSession,
    actor: CurrentUser,
    payload: HeaderWrite | None = None,
) -> HeaderAdmin:
    if payload is None:
        env = await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_HEADER)
        if not env.draft:
            return await site_header_service.admin_view(db)
        payload = HeaderWrite.model_validate(env.draft)
    result = await site_header_service.update(db, payload)
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_HEADER,
        status="published",
        payload=payload.model_dump(mode="json"),
        note="Published header",
        actor_id=actor.id,
    )
    await public_cache.invalidate_site_header()
    return result


@admin_router.get("/revisions", response_model=list[CmsRevisionSummary])
async def list_header_revisions(db: DbSession) -> list[CmsRevisionSummary]:
    return await cms_builder_service.list_revisions(db, cms_builder_service.TARGET_HEADER)


@admin_router.post("/revisions/{revision_id}/restore", response_model=DraftEnvelopeResponse)
async def restore_header_revision(
    revision_id: UUID,
    db: DbSession,
    actor: CurrentUser,
    body: PublishNoteRequest | None = None,
) -> DraftEnvelopeResponse:
    rev = await cms_builder_service.get_revision_or_404(
        db, cms_builder_service.TARGET_HEADER, revision_id
    )
    note = (body.note if body else "") or (
        f"Restored header revision v{rev.version_number} into draft"
    )
    await cms_builder_service.record_revision(
        db,
        target_key=cms_builder_service.TARGET_HEADER,
        status="draft",
        payload=rev.payload,
        note=note,
        actor_id=actor.id,
    )
    return await cms_builder_service.get_draft_envelope(db, cms_builder_service.TARGET_HEADER)


@admin_router.delete("", response_model=HeaderAdmin)
async def reset_header(db: DbSession) -> HeaderAdmin:
    """Restore the built-in menu and logo (removes the saved header)."""
    result = await site_header_service.reset(db)
    await public_cache.invalidate_site_header()
    return result


@admin_router.post("/logo", response_model=ImageUploaded, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_product_writes)
async def upload_header_logo(
    request: Request, image: Annotated[UploadFile, File()]
) -> ImageUploaded:
    """Store one navbar logo. Save the header with the returned `url` as `logo_src`."""
    del request
    return ImageUploaded(url=await site_header_service.upload_logo(image))
