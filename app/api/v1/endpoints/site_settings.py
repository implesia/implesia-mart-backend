from fastapi import APIRouter, Depends, Response

from app.api.deps import DbSession, no_store, require_module_for_method
from app.schemas.site_settings import SiteSettingsRead, SiteSettingsUpdate
from app.services import public_cache, site_settings_service

public_router = APIRouter()
admin_router = APIRouter(
    dependencies=[Depends(require_module_for_method("cms")), Depends(no_store)]
)


@public_router.get("", response_model=SiteSettingsRead)
async def read_settings(db: DbSession) -> Response:
    """Home/default SEO. Cached in Redis for 60s and invalidated on admin updates."""
    return await public_cache.cached_json_response(
        public_cache.SITE_SETTINGS_KEY,
        lambda: site_settings_service.public_view(db),
    )


@admin_router.get("", response_model=SiteSettingsRead)
async def read_settings_admin(db: DbSession) -> SiteSettingsRead:
    return await site_settings_service.admin_view(db)


@admin_router.patch("", response_model=SiteSettingsRead)
async def update_settings(db: DbSession, payload: SiteSettingsUpdate) -> SiteSettingsRead:
    result = await site_settings_service.update(db, payload)
    await public_cache.invalidate_site_settings()
    return result
