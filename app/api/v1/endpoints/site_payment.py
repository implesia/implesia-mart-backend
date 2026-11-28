from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile

from app.api.deps import DbSession, no_store, require_module_for_method
from app.core.config import settings
from app.rate_limit import limiter
from app.schemas.payment import PaymentSettingsAdmin, PaymentSettingsPublic
from app.services import payment_service, public_cache

public_router = APIRouter()
admin_router = APIRouter(
    dependencies=[Depends(require_module_for_method("cms")), Depends(no_store)]
)


@public_router.get("", response_model=PaymentSettingsPublic)
async def read_payment(db: DbSession) -> Response:
    """Bangla QR image (null when unset). Cached in Redis for 60s, invalidated on write."""
    return await public_cache.cached_json_response(
        public_cache.SITE_PAYMENT_KEY,
        lambda: payment_service.public_view(db),
    )


@admin_router.get("", response_model=PaymentSettingsAdmin)
async def read_payment_admin(db: DbSession) -> PaymentSettingsAdmin:
    return await payment_service.admin_view(db)


@admin_router.post("/qr", response_model=PaymentSettingsAdmin)
@limiter.limit(settings.rate_limit_product_writes)
async def upload_payment_qr(
    request: Request, db: DbSession, image: Annotated[UploadFile, File()]
) -> PaymentSettingsAdmin:
    """Upload or replace the Bangla QR image. The old file is deleted."""
    del request
    result = await payment_service.upload_qr(db, image)
    await public_cache.invalidate_site_payment()
    return result


@admin_router.delete("/qr", response_model=PaymentSettingsAdmin)
async def delete_payment_qr(db: DbSession) -> PaymentSettingsAdmin:
    result = await payment_service.delete_qr(db)
    await public_cache.invalidate_site_payment()
    return result
