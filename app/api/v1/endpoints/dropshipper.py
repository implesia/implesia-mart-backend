"""Dropshipper partner endpoints (/api/v1/dropshipper/*)."""

from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import FileResponse

from app.api.deps import CurrentUser, DbSession, RequireApprovedDropshipper, no_store
from app.core.config import settings
from app.rate_limit import limiter
from app.schemas.dropshipping import (
    DropshipperApplyRequest,
    DropshipperCatalogProductDetail,
    DropshipperCatalogResponse,
    DropshipperMeResponse,
    DropshipperNidSignedUrlsRead,
    DropshipperProfileRead,
    DropshipperProfileUpdate,
    DropshipperUploadResponse,
    PartnerNotificationPreferencesRead,
    PartnerNotificationPreferencesUpdate,
)
from app.services import dropshipping_service, private_kyc_storage

router = APIRouter(dependencies=[Depends(no_store)])


@router.post("/apply", response_model=DropshipperProfileRead, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_register)
async def apply_dropshipper(
    request: Request,
    payload: DropshipperApplyRequest,
    db: DbSession,
    user: CurrentUser,
) -> DropshipperProfileRead:
    from app.services import turnstile

    await turnstile.verify_checkout(request, payload.turnstile_token)
    return await dropshipping_service.apply_dropshipper(db, user, payload)


@router.get("/me", response_model=DropshipperMeResponse)
async def get_dropshipper_me(
    db: DbSession,
    user: CurrentUser,
) -> DropshipperMeResponse:
    return await dropshipping_service.get_me(db, user)


def _effective_api_base_url(request: Request) -> str:
    """Resolve public-facing API origin behind reverse proxies (avoiding http downgrade)."""
    proto = (
        (request.headers.get("x-forwarded-proto") or request.url.scheme or "https")
        .split(",")[0]
        .strip()
    )
    host = (
        (
            request.headers.get("x-forwarded-host")
            or request.headers.get("host")
            or request.url.netloc
        )
        .split(",")[0]
        .strip()
    )
    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


@router.get("/me/nid-urls", response_model=DropshipperNidSignedUrlsRead)
async def get_my_nid_urls(
    request: Request,
    db: DbSession,
    user: CurrentUser,
) -> DropshipperNidSignedUrlsRead:
    """Owner-only short-lived signed URLs (<= 10 min) for the caller's own NID docs."""
    return await dropshipping_service.get_my_nid_signed_urls(
        db,
        user,
        api_base_url=_effective_api_base_url(request),
    )


@router.patch("/profile", response_model=DropshipperProfileRead)
async def update_dropshipper_profile(
    payload: DropshipperProfileUpdate,
    db: DbSession,
    user: CurrentUser,
) -> DropshipperProfileRead:
    return await dropshipping_service.update_profile(db, user, payload)


@router.get("/notification-preferences", response_model=PartnerNotificationPreferencesRead)
async def get_notification_preferences(
    db: DbSession,
    user: CurrentUser,
) -> PartnerNotificationPreferencesRead:
    return await dropshipping_service.get_notification_preferences(db, user)


@router.patch("/notification-preferences", response_model=PartnerNotificationPreferencesRead)
async def patch_notification_preferences(
    payload: PartnerNotificationPreferencesUpdate,
    db: DbSession,
    user: CurrentUser,
) -> PartnerNotificationPreferencesRead:
    return await dropshipping_service.update_notification_preferences(db, user, payload)


@router.post("/profile/upload", response_model=DropshipperUploadResponse)
@limiter.limit(settings.rate_limit_kyc_uploads)
async def upload_dropshipper_asset(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    file: UploadFile = File(...),
    field: Literal["shop_logo", "nid_front", "nid_back"] = Form("shop_logo"),
) -> DropshipperUploadResponse:
    return await dropshipping_service.upload_partner_asset(
        db,
        user,
        file,
        field,
        api_base_url=_effective_api_base_url(request),
    )


@router.get("/kyc-files/signed")
async def serve_local_signed_kyc_file(
    token: str = Query(min_length=16, max_length=2048),
) -> FileResponse:
    """Local dev/test signed download route (disabled in production and when R2 is active)."""
    path, content_type = private_kyc_storage.resolve_local_signed_file(token)
    return FileResponse(
        path=path,
        media_type=content_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/catalog", response_model=DropshipperCatalogResponse)
async def get_dropshipper_catalog(
    db: DbSession,
    user: RequireApprovedDropshipper,
    q: str | None = Query(default=None, max_length=120),
    category: str | None = Query(default=None, max_length=80),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=60),
) -> DropshipperCatalogResponse:
    _ = user
    return await dropshipping_service.list_catalog(
        db, q=q, category=category, page=page, page_size=page_size
    )


@router.get("/catalog/{product_id}", response_model=DropshipperCatalogProductDetail)
async def get_dropshipper_catalog_product(
    product_id: str,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> DropshipperCatalogProductDetail:
    _ = user
    return await dropshipping_service.get_catalog_product(db, product_ref=product_id)
