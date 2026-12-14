"""Tests for catalog page_size bounds, store product publish/price edits, and preview routes."""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.product import Product
from app.models.user import User, UserRole
from app.services import storefront_engine_service
from tests.test_products import _create


async def _create_approved_dropshipper(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    phone: str,
    shop_slug: str,
) -> tuple[User, dict[str, str]]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Catalog Store Partner",
            "phone": phone,
            "email": f"ds_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    user = (
        await db_session.execute(select(User).where(User.email == f"ds_{phone}@example.com"))
    ).scalar_one()
    user.role = UserRole.DROPSHIPPER
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="Partner Test Store",
        shop_slug=shop_slug,
        shop_phone=phone,
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.commit()
    return user, headers


async def _create_dropship_product(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    *,
    title: str,
    price: int = 1200,
    dropship_price: int = 800,
    min_sell_price: int = 900,
) -> dict[str, object]:
    created = await _create(client, auth_headers, title=title, price=price, quantity=20)
    prod = await db_session.get(Product, uuid.UUID(str(created["id"])))
    assert prod is not None
    prod.allow_dropshipping = True
    prod.dropship_price = dropship_price
    prod.min_sell_price = min_sell_price
    await db_session.commit()
    return created


async def test_dropshipper_catalog_enforces_max_page_size_60_and_supports_search(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    _, ds_headers = await _create_approved_dropshipper(
        client, db_session, phone="01712000001", shop_slug="catalog-limit-shop"
    )
    await _create_dropship_product(client, auth_headers, db_session, title="Wireless Earbuds Pro")

    ok_res = await client.get(
        "/api/v1/dropshipper/catalog",
        headers=ds_headers,
        params={"page": 1, "page_size": 60},
    )
    assert ok_res.status_code == 200, ok_res.text
    assert any(p["title"] == "Wireless Earbuds Pro" for p in ok_res.json()["items"])

    search_res = await client.get(
        "/api/v1/dropshipper/catalog",
        headers=ds_headers,
        params={"q": "Earbuds", "page": 1, "page_size": 24},
    )
    assert search_res.status_code == 200, search_res.text
    assert len(search_res.json()["items"]) >= 1

    over_limit = await client.get(
        "/api/v1/dropshipper/catalog",
        headers=ds_headers,
        params={"page": 1, "page_size": 61},
    )
    assert over_limit.status_code == 422


async def test_store_product_price_edit_publish_toggle_and_preview_public_routes(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    user, ds_headers = await _create_approved_dropshipper(
        client, db_session, phone="01712000002", shop_slug="partner-publish-shop"
    )
    prod = await _create_dropship_product(
        client,
        auth_headers,
        db_session,
        title="Smart Kettle 2L",
        price=1500,
        dropship_price=800,
        min_sell_price=950,
    )
    prod_id = str(prod["id"])
    prod_slug = str(prod["slug"])

    # 1. Owner preview works even before visiting storefront settings (auto-provisions store)
    pre_preview = await client.get("/api/v1/dropshipper/store/preview", headers=ds_headers)
    assert pre_preview.status_code == 200, pre_preview.text
    assert pre_preview.json()["slug"] == "partner-publish-shop"

    # 2. Add product from catalog
    added = await client.post(
        "/api/v1/dropshipper/catalog/bulk-add",
        headers=ds_headers,
        json={"product_ids": [prod_id]},
    )
    assert added.status_code == 200, added.text
    assert added.json()["added"] == 1

    listed = await client.get("/api/v1/dropshipper/store/products", headers=ds_headers)
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == 1
    sp_id = items[0]["id"]
    assert items[0]["is_active"] is True

    # 3. Selling price validation: below wholesale (800) and below min_sell_price (950) -> 422
    too_low_wholesale = await client.patch(
        f"/api/v1/dropshipper/store/products/{sp_id}",
        headers=ds_headers,
        json={"selling_price": 750},
    )
    assert too_low_wholesale.status_code == 422

    too_low_min = await client.patch(
        f"/api/v1/dropshipper/store/products/{sp_id}",
        headers=ds_headers,
        json={"selling_price": 900},
    )
    assert too_low_min.status_code == 422

    # Valid selling price update succeeds
    updated = await client.patch(
        f"/api/v1/dropshipper/store/products/{sp_id}",
        headers=ds_headers,
        json={"selling_price": 1350},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["selling_price"] == 1350
    assert updated.json()["estimated_profit"] == 550

    # 4. Before store publish: public returns 404; owner & signed draft previews show product
    pub_before = await client.get(
        f"/api/v1/public/stores/partner-publish-shop/products/{prod_slug}"
    )
    assert pub_before.status_code == 404

    owner_prods = await client.get(
        "/api/v1/dropshipper/store/preview/products",
        headers=ds_headers,
        params={"page": 1, "page_size": 60},
    )
    assert owner_prods.status_code == 200, owner_prods.text
    assert [p["slug"] for p in owner_prods.json()["items"]] == [prod_slug]
    assert owner_prods.json()["items"][0]["selling_price"] == 1350

    owner_prod_detail = await client.get(
        f"/api/v1/dropshipper/store/preview/products/{prod_slug}",
        headers=ds_headers,
    )
    assert owner_prod_detail.status_code == 200, owner_prod_detail.text
    assert owner_prod_detail.json()["selling_price"] == 1350

    # Signed draft preview also returns products even while store is unpublished
    token_res = await storefront_engine_service.create_draft_preview_token(db_session, user)
    draft_token = str(token_res["token"])
    draft_prods = await client.get(
        "/api/v1/public/stores/partner-publish-shop/draft-preview/products",
        params={"token": draft_token, "page": 1, "page_size": 60},
    )
    assert draft_prods.status_code == 200, draft_prods.text
    assert [p["slug"] for p in draft_prods.json()["items"]] == [prod_slug]

    draft_prod_detail = await client.get(
        f"/api/v1/public/stores/partner-publish-shop/draft-preview/products/{prod_slug}",
        params={"token": draft_token},
    )
    assert draft_prod_detail.status_code == 200, draft_prod_detail.text
    assert draft_prod_detail.json()["selling_price"] == 1350

    # 5. Publish the store -> /public/stores/{slug}/products/{product_slug} returns 200
    pub_store = await client.post("/api/v1/dropshipper/store/publish", headers=ds_headers)
    assert pub_store.status_code == 200, pub_store.text
    assert pub_store.json()["is_published"] is True

    pub_after = await client.get(f"/api/v1/public/stores/partner-publish-shop/products/{prod_slug}")
    assert pub_after.status_code == 200, pub_after.text
    assert pub_after.json()["selling_price"] == 1350

    # 6. Unpublish product (is_active=False) -> 404 on public & preview; re-publish -> 200 again
    unpub_prod = await client.patch(
        f"/api/v1/dropshipper/store/products/{sp_id}",
        headers=ds_headers,
        json={"is_active": False},
    )
    assert unpub_prod.status_code == 200, unpub_prod.text
    assert unpub_prod.json()["is_active"] is False

    assert (
        await client.get(f"/api/v1/public/stores/partner-publish-shop/products/{prod_slug}")
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/dropshipper/store/preview/products/{prod_slug}",
            headers=ds_headers,
        )
    ).status_code == 404

    repub_prod = await client.patch(
        f"/api/v1/dropshipper/store/products/{sp_id}",
        headers=ds_headers,
        json={"is_active": True},
    )
    assert repub_prod.status_code == 200, repub_prod.text
    assert repub_prod.json()["is_active"] is True
    assert (
        await client.get(f"/api/v1/public/stores/partner-publish-shop/products/{prod_slug}")
    ).status_code == 200


async def test_draft_preview_product_routes_enforce_token_and_cross_store_security(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    user_a, headers_a = await _create_approved_dropshipper(
        client, db_session, phone="01712000003", shop_slug="draft-sec-store-a"
    )
    user_b, headers_b = await _create_approved_dropshipper(
        client, db_session, phone="01712000004", shop_slug="draft-sec-store-b"
    )
    prod = await _create_dropship_product(
        client,
        auth_headers,
        db_session,
        title="Security Test Blender",
        price=1600,
        dropship_price=900,
        min_sell_price=1000,
    )
    prod_id = str(prod["id"])
    prod_slug = str(prod["slug"])

    # Provision both draft stores and add product to Store B
    assert (
        await client.get("/api/v1/dropshipper/store/preview", headers=headers_a)
    ).status_code == 200
    assert (
        await client.get("/api/v1/dropshipper/store/preview", headers=headers_b)
    ).status_code == 200
    added_b = await client.post(
        "/api/v1/dropshipper/catalog/bulk-add",
        headers=headers_b,
        json={"product_ids": [prod_id]},
    )
    assert added_b.status_code == 200, added_b.text

    token_a = str(
        (await storefront_engine_service.create_draft_preview_token(db_session, user_a))["token"]
    )
    token_b = str(
        (await storefront_engine_service.create_draft_preview_token(db_session, user_b))["token"]
    )

    # 1. Invalid / tampered token -> 403 on both list and detail endpoints
    tampered = f"{token_b[:-4]}xxxx"
    for bad_token in ("not-a-valid-token", tampered):
        list_res = await client.get(
            "/api/v1/public/stores/draft-sec-store-b/draft-preview/products",
            params={"token": bad_token},
        )
        assert list_res.status_code == 403, list_res.text

        detail_res = await client.get(
            f"/api/v1/public/stores/draft-sec-store-b/draft-preview/products/{prod_slug}",
            params={"token": bad_token},
        )
        assert detail_res.status_code == 403, detail_res.text

    # 2. Valid token minted for Store A cannot access Store B (cross-store IDOR) -> 403
    idor_list = await client.get(
        "/api/v1/public/stores/draft-sec-store-b/draft-preview/products",
        params={"token": token_a},
    )
    assert idor_list.status_code == 403, idor_list.text

    idor_detail = await client.get(
        f"/api/v1/public/stores/draft-sec-store-b/draft-preview/products/{prod_slug}",
        params={"token": token_a},
    )
    assert idor_detail.status_code == 403, idor_detail.text

    # 3. Valid token for Store B succeeds and sets no-store + noindex headers
    ok_list = await client.get(
        "/api/v1/public/stores/draft-sec-store-b/draft-preview/products",
        params={"token": token_b},
    )
    assert ok_list.status_code == 200, ok_list.text
    assert ok_list.headers.get("cache-control") == "no-store"
    assert ok_list.headers.get("x-robots-tag") == "noindex, nofollow"
    assert [p["slug"] for p in ok_list.json()["items"]] == [prod_slug]

    ok_detail = await client.get(
        f"/api/v1/public/stores/draft-sec-store-b/draft-preview/products/{prod_slug}",
        params={"token": token_b},
    )
    assert ok_detail.status_code == 200, ok_detail.text
    assert ok_detail.headers.get("cache-control") == "no-store"
    assert ok_detail.headers.get("x-robots-tag") == "noindex, nofollow"
    assert ok_detail.json()["slug"] == prod_slug
