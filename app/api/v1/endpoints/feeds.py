"""Public product feed endpoints for Meta Commerce Manager & Google Merchant Center."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.api.deps import DbSession
from app.core.config import settings
from app.rate_limit import limiter
from app.services import product_feed_service

router = APIRouter()


def _site_base_url(request: Request) -> str:
    configured = settings.admin_base_url.strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


def _media_base_url(request: Request) -> str:
    configured = settings.media_public_base_url.strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


@router.get("/products.xml")
@limiter.limit(settings.rate_limit_default)
async def get_products_xml_feed(request: Request, db: DbSession) -> Response:
    """Return RSS 2.0 + Google Shopping XML feed of published, in-stock products."""
    xml_body = await product_feed_service.generate_product_feed_xml(
        db,
        site_url=_site_base_url(request),
        media_base_url=_media_base_url(request),
        use_cache=True,
    )
    return Response(
        content=xml_body,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=60"},
    )
