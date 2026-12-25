"""Dropshipper partner endpoints (/api/v1/dropshipper/*)."""

import uuid
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import FileResponse

from app.api.deps import (
    CurrentUser,
    DbSession,
    RequireApprovedDropshipper,
    no_store,
)
from app.api.deps import _is_trusted as _is_trusted_proxy_ip
from app.api.deps import _parse_ip as _parse_proxy_ip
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
    DropshipperWarningListResponse,
    DropshipperWarningRead,
    PartnerNotificationPreferencesRead,
    PartnerNotificationPreferencesUpdate,
    PartnerReferralSummaryResponse,
    PublicReferralCodeCheckResponse,
)
from app.services import dropship_referral_service, dropshipping_service, private_kyc_storage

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


@router.get("/referrals", response_model=PartnerReferralSummaryResponse)
async def get_my_referrals(
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> PartnerReferralSummaryResponse:
    return await dropship_referral_service.get_partner_referral_summary(db, user)


@router.get("/referral-code/check", response_model=PublicReferralCodeCheckResponse)
async def check_referral_code(
    db: DbSession,
    code: str = Query(..., min_length=1, max_length=32),
) -> PublicReferralCodeCheckResponse:
    return await dropship_referral_service.check_public_referral_code(db, code)


@router.get("/warnings", response_model=DropshipperWarningListResponse)
async def get_my_warnings(
    db: DbSession,
    user: CurrentUser,
    limit: int = Query(10, ge=1, le=50),
) -> DropshipperWarningListResponse:
    return await dropshipping_service.list_my_warnings(db, user.id, limit=limit)


@router.post("/warnings/{warning_id}/acknowledge", response_model=DropshipperWarningRead)
async def acknowledge_my_warning(
    warning_id: uuid.UUID,
    db: DbSession,
    user: CurrentUser,
) -> DropshipperWarningRead:
    return await dropshipping_service.partner_acknowledge_warning(db, user.id, warning_id)


def _trusted_api_hosts(request: Request) -> set[str]:
    """Hostnames (with optional port) allowed to appear in signed KYC preview URLs."""
    hosts: set[str] = set()
    req_netloc = (request.url.netloc or "").strip().lower()
    if req_netloc:
        hosts.add(req_netloc)
    for raw in (
        settings.admin_base_url,
        settings.media_public_base_url,
        *settings.cors_origins,
    ):
        val = (raw or "").strip()
        if not val:
            continue
        parsed = urlsplit(val if "://" in val else f"https://{val}")
        if parsed.netloc:
            hosts.add(parsed.netloc.lower())
    return hosts


def _is_valid_host_header(candidate: str) -> bool:
    if not candidate or len(candidate) > 255:
        return False
    return not any(ch in candidate for ch in ("/", "\\", "@", "?", "#", " ", "\t", "\r", "\n"))


def _effective_api_base_url(request: Request) -> str:
    """Resolve public-facing API origin behind reverse proxies without trusting arbitrary hosts."""
    trust_proxy_headers = True
    if settings.trusted_proxies:
        peer_host = request.client.host if request.client else ""
        peer_ip = _parse_proxy_ip(peer_host)
        trust_proxy_headers = peer_ip is not None and _is_trusted_proxy_ip(peer_ip)

    req_scheme = (request.url.scheme or "https").lower()
    proto = req_scheme if req_scheme in ("http", "https") else "https"
    if trust_proxy_headers:
        fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if fwd_proto in ("http", "https"):
            proto = fwd_proto

    req_host = (request.url.netloc or "").strip()
    host = req_host
    if trust_proxy_headers:
        fwd_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        if _is_valid_host_header(fwd_host) and fwd_host.lower() in _trusted_api_hosts(request):
            host = fwd_host

    if host and _is_valid_host_header(host):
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
