"""Public multi-tenant dropshipper storefront & checkout endpoints (/api/v1/public/stores/*)."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse

from app.api.deps import DbSession, PublicDbSession
from app.core.config import settings
from app.rate_limit import limiter, store_ip_key
from app.schemas.dropshipper_funnel import (
    PublicFunnelRead,
    StorefrontNewsletterSubscribeRequest,
    StorefrontNewsletterSubscribeResponse,
)
from app.schemas.dropshipper_hybrid import (
    PublicIncompleteCheckoutRequest,
    PublicIncompleteCheckoutResponse,
)
from app.schemas.dropshipper_store import (
    PublicStorefrontRead,
    PublicStoreOrderCreateRequest,
    PublicStoreOrderCreateResponse,
    PublicStoreOrderQuoteRequest,
    PublicStoreOrderQuoteResponse,
    PublicStoreProductListResponse,
    PublicStoreProductRead,
    PublicStoreReviewListResponse,
    PublicStoreRoutingRead,
)
from app.services import (
    dropship_marketing_kit_service,
    dropship_tracking_service,
    dropshipper_funnel_service,
    dropshipper_hybrid_service,
    dropshipper_store_service,
    meta_capi,
    storefront_domain_service,
    storefront_pages_service,
    turnstile,
    warranty_service,
)
from app.services.dropship_marketing_kit_service import PublicMarketingVisitRequest
from app.services.dropship_tracking_service import (
    PublicOrderTrackingRequest,
    PublicOrderTrackingResponse,
)
from app.services.dropshipper_store_service import StoreSlugRedirectError
from app.services.storefront_domain_service import PublicHostResolveResponse

router = APIRouter()


def _slug_redirect_response(target_slug: str, suffix: str = "") -> JSONResponse:
    location = f"{settings.api_v1_prefix}/public/stores/{target_slug}{suffix}"
    return JSONResponse(
        status_code=status.HTTP_301_MOVED_PERMANENTLY,
        content={"redirect_slug": target_slug},
        headers={
            "Location": location,
            "X-Store-Redirect-Slug": target_slug,
            "Cache-Control": "no-store",
        },
    )


@router.get("/resolve-host", response_model=PublicHostResolveResponse)
@limiter.limit(settings.rate_limit_domain_lookup)
async def resolve_public_store_host(
    request: Request,
    response: Response,
    db: PublicDbSession,
    host: str = Query(min_length=3, max_length=253),
) -> PublicHostResolveResponse:
    del request
    resolved = await storefront_domain_service.public_resolve_host(db, host)
    response.headers["Cache-Control"] = "public, max-age=60, s-maxage=60"
    return resolved


@router.get("/sitemap-slugs")
@limiter.limit(settings.rate_limit_default)
async def list_public_store_sitemap_slugs(
    request: Request,
    response: Response,
    db: PublicDbSession,
) -> dict[str, list[dict[str, str]]]:
    """List published partner store slugs (without primary custom domains) for sitemap.xml."""
    del request
    from sqlalchemy import select

    from app.models.dropshipper_store import DropshipperStore
    from app.models.dropshipping import DropshipperProfile, DropshipperStatus
    from app.models.storefront_domain import CustomDomainStatus, StorefrontCustomDomain

    active_primary_store_ids = (
        select(StorefrontCustomDomain.store_id)
        .where(
            StorefrontCustomDomain.status == CustomDomainStatus.ACTIVE.value,
            StorefrontCustomDomain.is_primary.is_(True),
        )
        .scalar_subquery()
    )
    rows = (
        await db.execute(
            select(DropshipperStore.slug, DropshipperStore.updated_at)
            .join(DropshipperProfile, DropshipperProfile.id == DropshipperStore.profile_id)
            .where(
                DropshipperStore.is_published.is_(True),
                DropshipperProfile.status == DropshipperStatus.APPROVED.value,
                DropshipperStore.id.not_in(active_primary_store_ids),
            )
            .order_by(DropshipperStore.updated_at.desc())
            .limit(500)
        )
    ).all()
    response.headers["Cache-Control"] = "public, max-age=300, s-maxage=300"
    return {
        "items": [
            {
                "slug": str(slug),
                "updated_at": updated_at.isoformat() if updated_at is not None else "",
            }
            for slug, updated_at in rows
        ]
    }


# Visibility reads are the source of truth SSR uses after `store:<slug>` HTML purge.
# A shared cache of a previous 200 (s-maxage + stale-while-revalidate) is rendered
# again and written back into the edge HTML cache. Do not store these responses.
# The HTML edge cache (frontend revalidate + tag purge) is the scale layer.
PUBLIC_STORE_VISIBILITY_CACHE_HEADERS: dict[str, str] = {
    "Cache-Control": "private, no-store",
    "CDN-Cache-Control": "no-store",
    "Cloudflare-CDN-Cache-Control": "no-store",
}


def _apply_visibility_cache(response: Response) -> None:
    for name, value in PUBLIC_STORE_VISIBILITY_CACHE_HEADERS.items():
        response.headers[name] = value


@router.get("/{slug}", response_model=PublicStorefrontRead)
@limiter.limit(settings.rate_limit_default)
async def get_public_store(
    slug: str,
    request: Request,
    response: Response,
    db: PublicDbSession,
) -> PublicStorefrontRead | Response:
    del request
    try:
        data = await dropshipper_store_service.public_get_store(db, slug)
    except StoreSlugRedirectError as exc:
        return _slug_redirect_response(exc.target_slug)
    ver_id = ""
    if isinstance(data.published_version, dict):
        ver_id = str(data.published_version.get("id") or "")
    etag_src = f"{data.slug}:{ver_id}:{data.primary_custom_domain or ''}:{int(data.orders_on_hold)}"
    response.headers["ETag"] = f'W/"{etag_src}"'
    _apply_visibility_cache(response)
    return data


@router.get("/{slug}/routing", response_model=PublicStoreRoutingRead)
@limiter.limit(settings.rate_limit_default)
async def get_public_store_routing(
    slug: str,
    request: Request,
    response: Response,
    db: PublicDbSession,
) -> PublicStoreRoutingRead:
    """Lightweight read-only routing lookup for proxy.ts (S3)."""
    del request
    data = await dropshipper_store_service.public_get_store_routing(db, slug)
    _apply_visibility_cache(response)
    return data


@router.get("/{slug}/products", response_model=PublicStoreProductListResponse)
@limiter.limit(settings.rate_limit_default)
async def list_public_store_products(
    slug: str,
    request: Request,
    response: Response,
    db: PublicDbSession,
    q: str | None = Query(default=None, max_length=120),
    category: str | None = Query(default=None, max_length=80),
    featured: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=60),
) -> PublicStoreProductListResponse | Response:
    del request
    try:
        data = await dropshipper_store_service.public_list_products(
            db,
            slug,
            q=q,
            category=category,
            featured=featured,
            page=page,
            page_size=page_size,
        )
    except StoreSlugRedirectError as exc:
        return _slug_redirect_response(exc.target_slug, "/products")
    _apply_visibility_cache(response)
    return data


@router.get("/{slug}/products/{product_slug}", response_model=PublicStoreProductRead)
@limiter.limit(settings.rate_limit_default)
async def get_public_store_product(
    slug: str,
    product_slug: str,
    request: Request,
    response: Response,
    db: PublicDbSession,
) -> PublicStoreProductRead | Response:
    del request
    try:
        data = await dropshipper_store_service.public_get_product(db, slug, product_slug)
    except StoreSlugRedirectError as exc:
        return _slug_redirect_response(exc.target_slug, f"/products/{product_slug}")
    _apply_visibility_cache(response)
    return data


@router.get("/{slug}/lp/{product_slug}", response_model=PublicStoreProductRead)
@limiter.limit(settings.rate_limit_default)
async def get_public_store_landing_product(
    slug: str,
    product_slug: str,
    request: Request,
    response: Response,
    db: PublicDbSession,
) -> PublicStoreProductRead | Response:
    """A-17: Server-gated landing funnel product endpoint (404 on Starter)."""
    del request
    try:
        data = await dropshipper_store_service.public_get_landing_funnel_product(
            db, slug, product_slug
        )
    except StoreSlugRedirectError as exc:
        return _slug_redirect_response(exc.target_slug, f"/lp/{product_slug}")
    _apply_visibility_cache(response)
    return data


@router.post("/{slug}/orders/quote", response_model=PublicStoreOrderQuoteResponse)
@limiter.limit(settings.rate_limit_default)
async def quote_public_store_order(
    slug: str,
    request: Request,
    payload: PublicStoreOrderQuoteRequest,
    db: DbSession,
) -> PublicStoreOrderQuoteResponse:
    del request
    return await dropshipper_store_service.public_quote_order(db, slug, payload)


@router.post(
    "/{slug}/orders",
    response_model=PublicStoreOrderCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(settings.rate_limit_orders)
async def create_public_store_order(
    slug: str,
    request: Request,
    payload: PublicStoreOrderCreateRequest,
    db: DbSession,
    background: BackgroundTasks,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")] = "",
) -> PublicStoreOrderCreateResponse:
    replay = await dropshipper_store_service.replayed_public_order(db, slug, idempotency_key)
    if replay is not None:
        return replay
    # Same Turnstile protection as main retail checkout: fail-closed in production,
    # verified via siteverify whenever TURNSTILE_SECRET_KEY is configured.
    await turnstile.verify_checkout(request, payload.turnstile_token)
    client_ip = meta_capi.client_ip_address(request)
    user_agent = request.headers.get("user-agent")
    return await dropshipper_store_service.public_create_order(
        db,
        slug,
        payload,
        idempotency_key=idempotency_key,
        background=background,
        client_ip=client_ip,
        user_agent=user_agent,
    )


@router.post(
    "/{slug}/incomplete-checkout",
    response_model=PublicIncompleteCheckoutResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit(settings.rate_limit_incomplete_checkout, key_func=store_ip_key)
async def capture_incomplete_checkout(
    slug: str,
    request: Request,
    payload: PublicIncompleteCheckoutRequest,
    db: DbSession,
) -> PublicIncompleteCheckoutResponse:
    del request
    return await dropshipper_hybrid_service.upsert_public_incomplete_checkout(db, slug, payload)


@router.get("/{slug}/reviews", response_model=PublicStoreReviewListResponse)
@limiter.limit(settings.rate_limit_default)
async def list_public_store_reviews(
    slug: str,
    request: Request,
    db: DbSession,
    product_slug: str | None = Query(default=None, max_length=160),
    limit: int = Query(default=12, ge=1, le=50),
) -> PublicStoreReviewListResponse:
    del request
    return await dropshipper_store_service.public_list_reviews(
        db,
        slug,
        product_slug=product_slug,
        limit=limit,
    )


@router.get("/{slug}/draft-preview", response_model=PublicStorefrontRead)
@limiter.limit("30/minute")
async def get_public_store_draft_preview(
    slug: str,
    request: Request,
    response: Response,
    db: DbSession,
    token: str = Query(min_length=16, max_length=1024),
) -> PublicStorefrontRead:
    del request
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return await dropshipper_store_service.public_get_draft_preview(db, slug, token)


@router.get("/{slug}/draft-preview/products", response_model=PublicStoreProductListResponse)
@limiter.limit("30/minute")
async def list_public_store_draft_preview_products(
    slug: str,
    request: Request,
    response: Response,
    db: DbSession,
    token: str = Query(min_length=16, max_length=1024),
    q: str | None = Query(default=None, max_length=120),
    category: str | None = Query(default=None, max_length=120),
    featured: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=60),
) -> PublicStoreProductListResponse:
    del request
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return await dropshipper_store_service.public_list_draft_preview_products(
        db,
        slug,
        token,
        q=q,
        category=category,
        featured=featured,
        page=page,
        page_size=page_size,
    )


@router.get("/{slug}/draft-preview/products/{product_slug}", response_model=PublicStoreProductRead)
@limiter.limit("30/minute")
async def get_public_store_draft_preview_product(
    slug: str,
    product_slug: str,
    request: Request,
    response: Response,
    db: DbSession,
    token: str = Query(min_length=16, max_length=1024),
) -> PublicStoreProductRead:
    del request
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return await dropshipper_store_service.public_get_draft_preview_product(
        db, slug, product_slug, token
    )


@router.post("/{slug}/order-tracking", response_model=PublicOrderTrackingResponse)
@limiter.limit("20/minute")
async def lookup_public_store_order_tracking(
    slug: str,
    request: Request,
    response: Response,
    payload: PublicOrderTrackingRequest,
    db: DbSession,
) -> PublicOrderTrackingResponse:
    del request
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return await dropship_tracking_service.lookup_public_store_order_tracking(db, slug, payload)


@router.post(
    "/{slug}/warranty-claims",
    response_model=warranty_service.PublicWarrantyClaimRead,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("10/minute")
async def submit_public_store_warranty_claim(
    slug: str,
    request: Request,
    response: Response,
    payload: warranty_service.PublicWarrantyClaimCreateRequest,
    db: DbSession,
) -> warranty_service.PublicWarrantyClaimRead:
    del request
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return await warranty_service.submit_store_warranty_claim(db, slug, payload)


@router.post(
    "/{slug}/warranty-claims/status",
    response_model=list[warranty_service.PublicWarrantyClaimRead],
)
@limiter.limit("20/minute")
async def list_public_store_warranty_claims(
    slug: str,
    request: Request,
    response: Response,
    payload: warranty_service.PublicWarrantyClaimStatusLookupRequest,
    db: DbSession,
) -> list[warranty_service.PublicWarrantyClaimRead]:
    del request
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return await warranty_service.list_store_order_warranty_claims(db, slug, payload)


@router.post("/{slug}/contact", status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute")
async def submit_public_store_contact(
    slug: str,
    request: Request,
    response: Response,
    payload: storefront_pages_service.StorefrontContactCreateRequest,
    db: DbSession,
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    await turnstile.verify_checkout(request, payload.turnstile_token)
    return await storefront_pages_service.submit_public_contact_inquiry(db, slug, payload)


@router.post(
    "/{slug}/marketing-visit",
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("120/minute")
async def record_public_marketing_visit(
    slug: str,
    request: Request,
    payload: PublicMarketingVisitRequest,
    db: DbSession,
) -> dict[str, bool]:
    recorded = await dropship_marketing_kit_service.record_public_visit_event(
        db,
        store_slug=slug,
        product_slug=payload.product_slug,
        channel=payload.channel,
        session_key=payload.session_key,
        user_agent=request.headers.get("user-agent") or "",
    )
    return {"recorded": recorded}


@router.get("/{slug}/funnels/{funnel_slug}", response_model=PublicFunnelRead)
@limiter.limit("120/minute")
async def get_public_store_funnel(
    slug: str,
    funnel_slug: str,
    request: Request,
    db: DbSession,
) -> PublicFunnelRead:
    del request
    return await dropshipper_funnel_service.public_get_funnel(
        db, store_slug=slug, funnel_slug=funnel_slug
    )


@router.post(
    "/{slug}/newsletter",
    response_model=StorefrontNewsletterSubscribeResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("20/minute")
async def subscribe_public_store_newsletter(
    slug: str,
    request: Request,
    response: Response,
    payload: StorefrontNewsletterSubscribeRequest,
    db: DbSession,
) -> StorefrontNewsletterSubscribeResponse:
    del request
    response.headers["Cache-Control"] = "no-store"
    return await dropshipper_funnel_service.public_subscribe_newsletter(
        db, store_slug=slug, payload=payload
    )
