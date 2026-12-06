from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile, status

from app.api.deps import CurrentUser, DbSession, no_store, require_module_for_method
from app.core.config import settings
from app.rate_limit import limiter
from app.schemas.site_footer import FooterAdmin, FooterPublic, FooterWrite, ImageUploaded
from app.services import public_cache, site_dropship_menu_service, site_footer_service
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
async def update_footer(db: DbSession, payload: FooterWrite) -> FooterAdmin:
    result = await site_footer_service.update(db, payload)
    await public_cache.invalidate_site_footer()
    return result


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
