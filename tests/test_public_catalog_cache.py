"""Anonymous public catalog GETs may be edge-cached; everything else stays no-store."""

from httpx import AsyncClient, Headers

from app.core.public_edge_cache import PUBLIC_EDGE_CACHE_CONTROL

PUBLIC_PRODUCTS = "/api/v1/products"
PUBLIC_SEARCH = "/api/v1/search"
PUBLIC_HOME = "/api/v1/home/banner"
PUBLIC_TREE = "/api/v1/categories/tree"


def _vary_tokens(headers: Headers) -> set[str]:
    return {part.strip().lower() for part in headers.get("vary", "").split(",") if part.strip()}


def _assert_public_cache(headers: Headers) -> None:
    assert headers["cache-control"] == PUBLIC_EDGE_CACHE_CONTROL
    vary = _vary_tokens(headers)
    assert "accept-encoding" in vary
    assert "cookie" not in vary
    assert "authorization" not in vary


async def test_anonymous_public_catalog_gets_are_edge_cacheable(client: AsyncClient) -> None:
    products = await client.get(PUBLIC_PRODUCTS, params={"page_size": 5})
    assert products.status_code == 200, products.text
    _assert_public_cache(products.headers)

    search = await client.get(PUBLIC_SEARCH, params={"q": "lamp"})
    assert search.status_code == 200, search.text
    _assert_public_cache(search.headers)

    home = await client.get(PUBLIC_HOME)
    assert home.status_code == 200, home.text
    _assert_public_cache(home.headers)

    tree = await client.get(PUBLIC_TREE)
    assert tree.status_code == 200, tree.text
    _assert_public_cache(tree.headers)


async def test_public_catalog_get_with_authorization_is_no_store(client: AsyncClient) -> None:
    response = await client.get(
        PUBLIC_PRODUCTS,
        params={"page_size": 5},
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"


async def test_public_catalog_get_with_cookie_is_no_store(client: AsyncClient) -> None:
    response = await client.get(
        PUBLIC_PRODUCTS,
        params={"page_size": 5},
        headers={"Cookie": "session=abc"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"


async def test_cors_origin_is_preserved_on_cached_catalog_get(client: AsyncClient) -> None:
    response = await client.get(
        PUBLIC_PRODUCTS,
        params={"page_size": 5},
        headers={"Origin": "http://testserver"},
    )
    assert response.status_code == 200, response.text
    _assert_public_cache(response.headers)
    assert "origin" in _vary_tokens(response.headers)


async def test_private_and_mutating_routes_stay_no_store(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    cart = await client.get("/api/v1/cart")
    assert cart.headers["cache-control"] == "no-store"

    auth_me = await client.get("/api/v1/auth/me")
    assert auth_me.status_code == 401
    assert auth_me.headers.get("cache-control") == "no-store"

    admin = await client.get("/api/v1/admin/products", headers=auth_headers)
    assert admin.status_code == 200, admin.text
    assert admin.headers["cache-control"] == "no-store"

    dropshipper = await client.get("/api/v1/dropshipper/me", headers=auth_headers)
    assert dropshipper.headers["cache-control"] == "no-store"

    customer = await client.get("/api/v1/customer/profile")
    assert customer.status_code == 401
    assert customer.headers.get("cache-control") == "no-store"

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@implesia.com", "password": "wrong-password"},
    )
    assert login.status_code in {401, 422}
    assert login.headers.get("cache-control") == "no-store"


async def test_non_200_public_catalog_get_stays_no_store(client: AsyncClient) -> None:
    missing = await client.get("/api/v1/products/00000000-0000-0000-0000-000000000001")
    assert missing.status_code == 404
    assert missing.headers["cache-control"] == "no-store"

    invalid = await client.get(PUBLIC_PRODUCTS, params={"page": 0})
    assert invalid.status_code == 422
    assert invalid.headers["cache-control"] == "no-store"


async def test_public_store_visibility_json_stays_private_no_store(client: AsyncClient) -> None:
    response = await client.get("/api/v1/public/stores/missing-store")
    assert response.status_code == 404
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["cdn-cache-control"] == "no-store"
