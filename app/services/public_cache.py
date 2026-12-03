"""Lightweight 60-second Redis response caching for hot public storefront GET endpoints.

Falls back gracefully via `redis_client` when Redis is unavailable, and exposes
explicit invalidation helpers invoked immediately on Admin write endpoints so
price/stock/CMS edits become visible without waiting for TTL expiry.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import Response
from pydantic import BaseModel

from app.services.redis_client import redis_client

PUBLIC_CACHE_TTL_SECONDS = 60
PUBLIC_CACHE_CONTROL = "public, max-age=30, s-maxage=60, stale-while-revalidate=300"

DELIVERY_RATES_KEY = "pub:delivery:rates"
CATEGORY_TREE_KEY = "pub:categories:tree"
SITE_HEADER_KEY = "pub:site:header"
SITE_FOOTER_KEY = "pub:site:footer"
SITE_CONTACT_KEY = "pub:site:contact"
SITE_PAYMENT_KEY = "pub:site:payment"
SITE_SETTINGS_KEY = "pub:site:settings"
DROPSHIPPING_PLANS_KEY = "pub:dropshipping:plans"
DROPSHIPPING_SETTINGS_KEY = "pub:dropshipping:settings"
DROPSHIPPING_CATALOG_PREVIEW_KEY = "pub:dropshipping:catalog-preview"


def product_id_key(product_id: uuid.UUID | str) -> str:
    return f"pub:product:id:{product_id}"


def product_slug_key(slug: str) -> str:
    return f"pub:product:slug:{slug.strip().lower()}"


async def get_or_set_model_json(
    key: str,
    loader: Callable[[], Awaitable[BaseModel]],
    *,
    ttl_seconds: int = PUBLIC_CACHE_TTL_SECONDS,
) -> str:
    cached = await redis_client.get_str(key)
    if cached is not None:
        return cached
    model = await loader()
    body = model.model_dump_json()
    await redis_client.set_str(key, body, ttl_seconds=ttl_seconds)
    return body


async def cached_json_response(
    key: str,
    loader: Callable[[], Awaitable[BaseModel]],
    *,
    ttl_seconds: int = PUBLIC_CACHE_TTL_SECONDS,
    cache_control: str = PUBLIC_CACHE_CONTROL,
) -> Response:
    body = await get_or_set_model_json(key, loader, ttl_seconds=ttl_seconds)
    return Response(
        content=body,
        media_type="application/json",
        headers={"Cache-Control": cache_control},
    )


async def invalidate_product(
    product_id: uuid.UUID | str | None = None,
    slug: str | None = None,
    old_slug: str | None = None,
) -> None:
    if product_id is not None:
        await redis_client.delete_key(product_id_key(product_id))
    if slug:
        await redis_client.delete_key(product_slug_key(slug))
    if old_slug and old_slug != slug:
        await redis_client.delete_key(product_slug_key(old_slug))


async def invalidate_all_products() -> None:
    """Drop every cached public product page (slug history, pricing limits, shared settings)."""
    await redis_client.delete_prefix("pub:product:")


async def invalidate_delivery_rates() -> None:
    await redis_client.delete_key(DELIVERY_RATES_KEY)


async def invalidate_category_tree() -> None:
    await redis_client.delete_key(CATEGORY_TREE_KEY)


async def invalidate_site_header() -> None:
    await redis_client.delete_key(SITE_HEADER_KEY)


async def invalidate_site_footer() -> None:
    await redis_client.delete_key(SITE_FOOTER_KEY)


async def invalidate_site_contact() -> None:
    await redis_client.delete_key(SITE_CONTACT_KEY)


async def invalidate_site_payment() -> None:
    await redis_client.delete_key(SITE_PAYMENT_KEY)


async def invalidate_site_settings() -> None:
    await redis_client.delete_key(SITE_SETTINGS_KEY)


async def invalidate_dropshipping_plans() -> None:
    await redis_client.delete_key(DROPSHIPPING_PLANS_KEY)


async def invalidate_dropshipping_settings() -> None:
    await redis_client.delete_key(DROPSHIPPING_SETTINGS_KEY)
