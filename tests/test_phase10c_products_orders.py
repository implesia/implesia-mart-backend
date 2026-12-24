"""Phase 10C regression tests: external product delete 204, store description isolation,
slug derivation/redirect, and partner risk-check phone variant matching + bilingual 403."""

from __future__ import annotations

import json
import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import DropshipperPlan
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.order import Order, OrderStatus
from app.models.product import Product, ProductSlugRedirect
from app.models.user import User, UserRole
from app.services import dropship_subscription_service
from tests.test_products import _create


async def _create_approved_partner(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    phone: str,
    shop_slug: str,
    grant_growth: bool = False,
) -> tuple[User, dict[str, str]]:
    res = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": "Phase10C Partner",
            "phone": phone,
            "email": f"p10c_{phone}@example.com",
            "password": "Password123!",
        },
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    user = (
        await db_session.execute(select(User).where(User.email == f"p10c_{phone}@example.com"))
    ).scalar_one()
    user.role = UserRole.DROPSHIPPER
    profile = DropshipperProfile(
        user_id=user.id,
        shop_name="Phase10C Shop",
        shop_slug=shop_slug,
        shop_phone=phone,
        status=DropshipperStatus.APPROVED.value,
    )
    db_session.add(profile)
    await db_session.commit()

    if grant_growth:
        await dropship_subscription_service.ensure_default_plans(db_session)
        growth = (
            await db_session.execute(
                select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
            )
        ).scalar_one()
        await dropship_subscription_service._activate_subscription(
            db_session,
            dropshipper_id=user.id,
            plan=growth,
            billing_cycle="monthly",
            auto_renew=False,
        )
        await db_session.commit()

    return user, headers


async def test_external_product_delete_returns_204_and_removes_row(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, ds_headers = await _create_approved_partner(
        client,
        db_session,
        phone="01710100001",
        shop_slug="p10c-ext-del-shop",
        grant_growth=True,
    )
    created = await client.post(
        "/api/v1/dropshipper/external-products",
        headers=ds_headers,
        json={"title": "Handmade Cotton Tote", "price": 450, "stock": 10},
    )
    assert created.status_code == 201, created.text
    ext_id = created.json()["id"]

    deleted = await client.delete(
        f"/api/v1/dropshipper/external-products/{ext_id}",
        headers=ds_headers,
    )
    assert deleted.status_code == 204
    assert deleted.content == b""

    listed = await client.get("/api/v1/dropshipper/external-products", headers=ds_headers)
    assert listed.status_code == 200, listed.text
    assert all(item["id"] != ext_id for item in listed.json()["items"])


async def test_public_store_product_returns_own_description_never_cross_product(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    _, ds_headers = await _create_approved_partner(
        client, db_session, phone="01710100002", shop_slug="p10c-desc-shop"
    )
    p1 = await _create(
        client,
        auth_headers,
        title="Prestige Electric Kettle 1.5L",
        price=1200,
        quantity=15,
    )
    p2 = await _create(
        client,
        auth_headers,
        title="30L Storage Water Heater",
        price=9500,
        quantity=10,
    )
    prod1 = await db_session.get(Product, uuid.UUID(str(p1["id"])))
    prod2 = await db_session.get(Product, uuid.UUID(str(p2["id"])))
    assert prod1 is not None and prod2 is not None
    prod1.allow_dropshipping = True
    prod1.dropship_price = 800
    prod1.content = {**(prod1.content or {}), "description": "Fast-boil 1.5L stainless kettle."}
    prod2.allow_dropshipping = True
    prod2.dropship_price = 7000
    prod2.content = {**(prod2.content or {}), "description": "Heavy-duty 30L wall-mounted geyser."}
    await db_session.commit()

    added = await client.post(
        "/api/v1/dropshipper/catalog/bulk-add",
        headers=ds_headers,
        json={"product_ids": [str(prod1.id), str(prod2.id)]},
    )
    assert added.status_code == 200, added.text
    pub = await client.post("/api/v1/dropshipper/store/publish", headers=ds_headers)
    assert pub.status_code == 200, pub.text

    res1 = await client.get(f"/api/v1/public/stores/p10c-desc-shop/products/{prod1.slug}")
    assert res1.status_code == 200, res1.text
    assert res1.json()["description"] == "Fast-boil 1.5L stainless kettle."

    res2 = await client.get(f"/api/v1/public/stores/p10c-desc-shop/products/{prod2.slug}")
    assert res2.status_code == 200, res2.text
    assert res2.json()["description"] == "Heavy-duty 30L wall-mounted geyser."


async def test_new_product_slug_derived_from_title_and_duplicate_rename_redirects(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    created = await _create(
        client,
        auth_headers,
        title="Ceramic Coffee Mug Set",
        price=650,
        quantity=12,
    )
    assert created["slug"] == "ceramic-coffee-mug-set"

    dup = await client.post(
        f"/api/v1/admin/products/{created['id']}/duplicate",
        headers=auth_headers,
    )
    assert dup.status_code == 201, dup.text
    dup_id = dup.json()["id"]
    old_copy_slug = dup.json()["slug"]
    assert old_copy_slug.endswith("-copy")

    renamed = await client.patch(
        f"/api/v1/admin/products/{dup_id}",
        headers=auth_headers,
        data={"payload": json.dumps({"title": "Bamboo Serving Tray"})},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["slug"] == "bamboo-serving-tray"

    redirect = await db_session.scalar(
        select(ProductSlugRedirect).where(ProductSlugRedirect.slug == old_copy_slug)
    )
    assert redirect is not None
    assert str(redirect.product_id) == dup_id


async def test_partner_risk_check_matches_owned_phone_variants_and_returns_bilingual_403(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user, ds_headers = await _create_approved_partner(
        client, db_session, phone="01710100003", shop_slug="p10c-risk-shop"
    )
    # Seed an order owned by this partner whose phone is stored in +880 format
    order = Order(
        number="IMP-P10C-0001",
        source="direct",
        dropshipper_id=user.id,
        customer_name="Repeat Buyer",
        phone="+8801719998877",
        district="Dhaka",
        area="Mirpur",
        address="House 12, Road 4",
        delivery_zone="inside",
        payment_method="cod",
        status=OrderStatus.DELIVERED.value,
        subtotal=1000,
        shipping=70,
        total=1070,
    )
    db_session.add(order)
    await db_session.commit()

    # Querying in local 017... format matches the +88017... owned order -> 200
    ok_res = await client.get(
        "/api/v1/dropshipper/risk-check",
        headers=ds_headers,
        params={"phone": "01719998877"},
    )
    assert ok_res.status_code == 200, ok_res.text
    assert ok_res.json()["own_db"]["total_orders"] >= 1

    # Querying an unowned phone -> 403 with code + bilingual message_bn
    denied = await client.get(
        "/api/v1/dropshipper/risk-check",
        headers=ds_headers,
        params={"phone": "01710009999"},
    )
    assert denied.status_code == 403, denied.text
    err = denied.json()["error"]
    assert err["code"] == "fraud_check_phone_not_owned"
    assert err["message_bn"]
