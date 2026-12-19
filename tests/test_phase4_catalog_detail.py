"""Regression tests for Phase 4 GET /api/v1/dropshipper/catalog/{product_id}."""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.product import Product
from app.models.user import User, UserRole
from tests.test_products import _create


async def _register_approved_partner(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    phone: str,
) -> dict[str, str]:
    email = f"phase4-{uuid.uuid4().hex[:8]}@example.com"
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Phase4 Partner",
            "phone": phone,
            "email": email,
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    user = (
        await db_session.execute(select(User).where(User.email == email))
    ).scalar_one()
    user.role = UserRole.DROPSHIPPER
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="Phase4 Shop",
        shop_slug=f"phase4-shop-{uuid.uuid4().hex[:6]}",
        shop_phone=phone,
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.commit()
    return {"Authorization": f"Bearer {token}"}


async def test_catalog_product_detail_by_id_and_slug_never_leaks_cost_or_supplier(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    created = await _create(client, auth_headers, title="Phase4 Smart Blender")
    product_id = uuid.UUID(str(created["id"]))
    prod = await db_session.get(Product, product_id)
    assert prod is not None
    prod.published = True
    prod.allow_dropshipping = True
    prod.dropship_price = 1200
    prod.price = 1800
    prod.min_sell_price = 1400
    prod.max_sell_price = 2400
    prod.cost_price = 900
    prod.is_verified = True
    prod.warranty_months = 6
    prod.warranty_type = "replacement"
    prod.warranty_covered_en = "Motor burn-out"
    prod.warranty_covered_bn = "মোটর পুড়ে গেলে"
    await db_session.commit()

    partner_headers = await _register_approved_partner(
        client, db_session, phone="01719000001"
    )

    by_id = await client.get(
        f"/api/v1/dropshipper/catalog/{product_id}",
        headers=partner_headers,
    )
    assert by_id.status_code == 200, by_id.text
    data = by_id.json()
    assert data["id"] == str(product_id)
    assert data["dropship_price"] == 1200
    assert data["is_verified"] is True
    assert data["warranty_months"] == 6
    assert data["warranty_type"] == "replacement"
    assert data["warranty_covered_bn"] == "মোটর পুড়ে গেলে"
    assert "cost_price" not in data
    assert "supplier_id" not in data

    by_slug = await client.get(
        f"/api/v1/dropshipper/catalog/{prod.slug}",
        headers=partner_headers,
    )
    assert by_slug.status_code == 200, by_slug.text
    assert by_slug.json()["id"] == str(product_id)

    # Non-dropshippable product must 404
    hidden = await _create(client, auth_headers, title="Phase4 Private Only")
    hidden_res = await client.get(
        f"/api/v1/dropshipper/catalog/{hidden['id']}",
        headers=partner_headers,
    )
    assert hidden_res.status_code == 404

    # Unauthenticated request must 401
    unauth = await client.get(f"/api/v1/dropshipper/catalog/{product_id}")
    assert unauth.status_code == 401
