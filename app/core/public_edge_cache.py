"""Safe edge-cache policy for unauthenticated public catalog and storefront GETs.

``no-store`` is not a global middleware default. Routes set it with the
``no_store`` dependency in ``app/api/deps.py``, or with an explicit header.
This module decides when an allowlisted public GET may replace that with a
short shared-cache header.
"""

from __future__ import annotations

import re

from starlette.requests import Request
from starlette.responses import Response

from app.core.config import settings

PUBLIC_EDGE_CACHE_CONTROL = "public, max-age=0, s-maxage=60, stale-while-revalidate=300"
PRIVATE_CACHE_CONTROL = "no-store"

# Auth is Bearer JWT. The API does not set session cookies. Any Cookie header
# is treated as unsafe for a shared cache. Common API-key headers are included
# even though inbound catalog auth does not use them.
_AUTH_REQUEST_HEADERS = ("authorization", "x-api-key", "api-key", "x-auth-token")

_API = settings.api_v1_prefix.rstrip("/")

# Exact public catalog / storefront GET paths. Partner dashboard routes under
# ``/dropshipper`` are not listed. Store visibility JSON under
# ``/public/stores/{slug}`` stays ``private, no-store`` so an unpublish cannot
# be replayed from a shared cache.
_EXACT_PATHS = frozenset(
    {
        f"{_API}/products",
        f"{_API}/search",
        f"{_API}/categories/tree",
        f"{_API}/delivery",
        f"{_API}/site/header",
        f"{_API}/site/footer",
        f"{_API}/site/contact",
        f"{_API}/site/settings",
        f"{_API}/site/payment",
        f"{_API}/public/dropshipping/plans",
        f"{_API}/public/dropshipping/settings",
        f"{_API}/public/dropshipping/catalog-preview",
    }
)

_PREFIX_PATHS = (
    f"{_API}/home/",
    f"{_API}/pages/",
)

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"

_PATH_PATTERNS = (
    re.compile(rf"^{re.escape(_API)}/products/by-slug/{_SLUG}$"),
    re.compile(rf"^{re.escape(_API)}/products/{_UUID}$"),
    re.compile(rf"^{re.escape(_API)}/products/{_UUID}/reviews$"),
    re.compile(rf"^{re.escape(_API)}/categories/{_SLUG}$"),
    re.compile(rf"^{re.escape(_API)}/categories/{_SLUG}/products$"),
)


def is_public_catalog_path(path: str) -> bool:
    """Return True when ``path`` is an allowlisted public catalog/storefront GET."""
    if path in _EXACT_PATHS:
        return True
    if any(path.startswith(prefix) for prefix in _PREFIX_PATHS):
        return True
    return any(pattern.fullmatch(path) is not None for pattern in _PATH_PATTERNS)


def request_has_auth_credentials(request: Request) -> bool:
    """True when the caller sent a bearer/API token or any Cookie header."""
    if request.headers.get("cookie"):
        return True
    return any(request.headers.get(name) for name in _AUTH_REQUEST_HEADERS)


def response_sets_cookie(response: Response) -> bool:
    return bool(response.headers.get("set-cookie"))


def merge_vary(existing: str | None) -> str:
    """Keep CORS ``Origin`` and add ``Accept-Encoding``.

    ``Authorization`` and ``Cookie`` are omitted on purpose: this header is
    applied only when those request headers are absent, and Cloudflare will
    not cache a response that varies on ``Cookie``.
    """
    parts: list[str] = []
    seen: set[str] = set()
    for raw in (existing or "").split(","):
        token = raw.strip()
        key = token.lower()
        if token and key not in seen:
            parts.append(token)
            seen.add(key)
    if "accept-encoding" not in seen:
        parts.append("Accept-Encoding")
    return ", ".join(parts)


def _already_no_store(response: Response) -> bool:
    current = (response.headers.get("cache-control") or "").lower()
    return "no-store" in current


def apply_public_edge_cache(request: Request, response: Response) -> None:
    """Set shared-cache headers on eligible catalog GETs; keep private traffic uncached."""
    eligible = (
        is_public_catalog_path(request.url.path)
        and request.method == "GET"
        and response.status_code == 200
        and not request_has_auth_credentials(request)
        and not response_sets_cookie(response)
    )
    if eligible:
        response.headers["Cache-Control"] = PUBLIC_EDGE_CACHE_CONTROL
        response.headers["Vary"] = merge_vary(response.headers.get("vary"))
        return

    must_not_store = (
        is_public_catalog_path(request.url.path)
        or request.method != "GET"
        or response.status_code != 200
        or request_has_auth_credentials(request)
        or response_sets_cookie(response)
    )
    if must_not_store and not _already_no_store(response):
        response.headers["Cache-Control"] = PRIVATE_CACHE_CONTROL
