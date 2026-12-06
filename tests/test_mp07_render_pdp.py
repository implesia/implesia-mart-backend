"""Tests for Phase 7: PDP blocks, image_src fallback, real reviews, signed draft preview token."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.product import Product
from app.models.review import ProductReview
from app.models.user import User, UserRole
from tests.conftest import TEST_PASSWORD


async def _seed_store_product_and_review(
    db: AsyncSession,
    *,
    with_review: bool = True,
) -> tuple[User, str, DropshipperStore, Product]:
    uid = uuid.uuid4().hex[:8]
    email = f"p7-{uid}@example.com"
    digits = "".join(str(int(c, 16) % 10) for c in uid[:8])
    user = User(
        email=email,
        full_name="Phase7 Partner",
        phone=f"019{digits}",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.TRUSTED.value,
        shop_slug=f"p7-{uid}",
        shop_name=f"P7 Electronics {uid}",
        shop_phone="01711223344",
        available_balance=1000,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=f"p7-{uid}",
        is_published=True,
        template_id="modern_tech",
        brand_config={"shop_name": f"P7 Electronics {uid}", "phone": "01711223344"},
    )
    db.add(store)
    await db.flush()

    # Product intentionally has empty image_src to verify fallback to content.gallery[0]
    product = Product(
        title=f"Smart Watch S9 {uid}",
        slug=f"smart-watch-s9-{uid}",
        price=2500,
        dropship_price=1600,
        min_sell_price=2000,
        quantity=30,
        status="available",
        published=True,
        allow_dropshipping=True,
        image_src="",
        content={
            "description": "AMOLED display smartwatch with calling.",
            "gallery": [{"kind": "image", "src": "/media/products/watch-s9.jpg", "alt": "Watch"}],
            "highlights": ["AMOLED Display", "Bluetooth Calling", "7-Day Battery"],
            "specifications": [{"label": "Display", "value": "1.96 inch AMOLED"}],
            "faqs": [{"question": "Is it waterproof?", "answer": "IP68 splash resistant."}],
        },
    )
    db.add(product)
    await db.flush()

    db.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=product.id,
            selling_price=2490,
            compare_at_price=2990,
            is_featured=True,
        )
    )

    if with_review:
        db.add(
            ProductReview(
                product_id=product.id,
                user_id=user.id,
                rating=5,
                headline="Excellent watch",
                comment="Display quality is super crisp.",
                is_verified_purchase=True,
                is_published=True,
            )
        )
    await db.commit()
    return user, email, store, product


async def _login(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.mark.anyio
async def test_pdp_image_fallback_blocks_and_real_reviews_only(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _u1, _e1, store_with_rev, prod1 = await _seed_store_product_and_review(
        db_session, with_review=True
    )
    _u2, _e2, store_empty_rev, _prod2 = await _seed_store_product_and_review(
        db_session, with_review=False
    )

    # 1. Product detail falls back image_src to gallery[0] and returns highlights/specs/faqs
    pdp = await client.get(f"/api/v1/public/stores/{store_with_rev.slug}/products/{prod1.slug}")
    assert pdp.status_code == 200, pdp.text
    body = pdp.json()
    assert body["image_src"] == "/media/products/watch-s9.jpg"
    assert len(body["highlights"]) == 3
    assert body["specs"][0]["label"] == "Display"
    assert body["faqs"][0]["question"] == "Is it waterproof?"

    # 2. Store with real approved review returns it
    rev_ok = await client.get(f"/api/v1/public/stores/{store_with_rev.slug}/reviews")
    assert rev_ok.status_code == 200, rev_ok.text
    assert rev_ok.json()["total"] == 1
    assert rev_ok.json()["items"][0]["headline"] == "Excellent watch"

    # 3. Store without real reviews returns empty list (never fake reviews)
    rev_empty = await client.get(f"/api/v1/public/stores/{store_empty_rev.slug}/reviews")
    assert rev_empty.status_code == 200, rev_empty.text
    assert rev_empty.json()["items"] == []
    assert rev_empty.json()["total"] == 0


@pytest.mark.anyio
async def test_signed_draft_preview_token_valid_and_tampered(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _u, email, store, _p = await _seed_store_product_and_review(db_session, with_review=False)
    headers = await _login(client, email)

    tok_res = await client.post("/api/v1/dropshipper/store/builder/preview-token", headers=headers)
    assert tok_res.status_code == 200, tok_res.text
    token = tok_res.json()["token"]
    assert tok_res.json()["preview_path"].startswith(f"/preview/store/{store.slug}?token=")

    # Valid signed token resolves draft version with no-store & noindex headers
    prev_ok = await client.get(
        f"/api/v1/public/stores/{store.slug}/draft-preview",
        params={"token": token},
    )
    assert prev_ok.status_code == 200, prev_ok.text
    assert prev_ok.headers["cache-control"] == "no-store"
    assert "noindex" in prev_ok.headers["x-robots-tag"]
    assert prev_ok.json()["published_version"] is not None

    # Tampered token rejected with 403
    prev_bad = await client.get(
        f"/api/v1/public/stores/{store.slug}/draft-preview",
        params={"token": token[:-4] + "dead"},
    )
    assert prev_bad.status_code == 403

    # Wrong store slug rejected with 403
    prev_wrong = await client.get(
        "/api/v1/public/stores/other-store/draft-preview",
        params={"token": token},
    )
    assert prev_wrong.status_code == 403
