from fastapi import APIRouter, Depends, Response

from app.api.deps import DbSession, no_store, require_module_for_method
from app.schemas.site_contact import SiteContactAdmin, SiteContactPublic, SiteContactWrite
from app.services import public_cache, site_contact_service

public_router = APIRouter()
admin_router = APIRouter(
    dependencies=[Depends(require_module_for_method("cms")), Depends(no_store)]
)


@public_router.get("", response_model=SiteContactPublic)
async def read_contact(db: DbSession) -> Response:
    """The store's phone, WhatsApp and email. Cached in Redis for 60s, invalidated on update."""
    return await public_cache.cached_json_response(
        public_cache.SITE_CONTACT_KEY,
        lambda: site_contact_service.public_view(db),
    )


@admin_router.get("", response_model=SiteContactAdmin)
async def read_contact_admin(db: DbSession) -> SiteContactAdmin:
    return await site_contact_service.admin_view(db)


@admin_router.put("", response_model=SiteContactAdmin)
async def update_contact(db: DbSession, payload: SiteContactWrite) -> SiteContactAdmin:
    result = await site_contact_service.update(db, payload)
    await public_cache.invalidate_site_contact()
    return result
