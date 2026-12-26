"""Targeted tests for Storefront Builder Upgrade & Funnels Builder."""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipper_subscription import DropshipperPlan
from app.models.dropshipping import DropshipperProfile
from tests.helpers_kyc import upload_test_nid_tokens
from tests.test_products import _create


def test_migration_0169_upgrade_downgrade_upgrade() -> None:
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0169_storefront_funnels_and_leads.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0169_funnels", mig_path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id TEXT PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE dropshipper_stores (id TEXT PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        tables = set(sa.inspect(conn).get_table_names())
        assert "dropshipper_funnels" in tables
        assert "storefront_newsletter_subscribers" in tables

        with Operations.context(MigrationContext.configure(conn)):
            mig.downgrade()
        tables_after_down = set(sa.inspect(conn).get_table_names())
        assert "dropshipper_funnels" not in tables_after_down
        assert "storefront_newsletter_subscribers" not in tables_after_down

        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        assert "dropshipper_funnels" in set(sa.inspect(conn).get_table_names())


async def _setup_approved_partner(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    *,
    phone: str,
    email: str,
    shop_name: str,
) -> tuple[dict[str, str], uuid.UUID, uuid.UUID]:
    reg = await client.post(
        "/api/v1/customer/auth/register",
        json={
            "full_name": shop_name,
            "phone": phone,
            "email": email,
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    nid_tokens = await upload_test_nid_tokens(client, headers)
    applied = await client.post(
        "/api/v1/dropshipper/apply",
        headers=headers,
        json={
            "shop_name": shop_name,
            "shop_phone": phone,
            "nid_number": "9988776655",
            **nid_tokens,
            "payout_method": "bkash",
            "payout_account_number": phone,
            "payout_account_name": shop_name,
            "policy_accepted": True,
        },
    )
    assert applied.status_code == 201, applied.text
    profile_id = uuid.UUID(applied.json()["id"])
    appr = await client.post(
        f"/api/v1/admin/dropshipping/partners/{profile_id}/approve",
        headers=auth_headers,
    )
    assert appr.status_code == 200, appr.text
    prof = await db_session.get(DropshipperProfile, profile_id)
    assert prof is not None
    return headers, profile_id, prof.user_id


async def test_funnels_plan_caps_starter_growth_business_and_public_funnel(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    headers, _profile_id, user_id = await _setup_approved_partner(
        client,
        auth_headers,
        db_session,
        phone="01788001101",
        email="funnel.cap@example.com",
        shop_name="Funnel Cap Shop",
    )

    # Auto-provision partner store
    st_res = await client.get("/api/v1/dropshipper/store", headers=headers)
    assert st_res.status_code == 200, st_res.text

    # Create a dropship-enabled catalog product & add + publish to partner store
    prod = await _create(
        client,
        auth_headers,
        price=1500,
        cost_price=600,
        quantity=20,
        title="Funnel Smart Kettle",
    )
    prod_id = prod["id"]
    from app.models.product import Product as ProductModel

    prod_row = await db_session.get(ProductModel, uuid.UUID(prod_id))
    assert prod_row is not None
    prod_row.published = True
    prod_row.allow_dropshipping = True
    prod_row.dropship_price = 800
    await db_session.commit()

    imp = await client.post(
        "/api/v1/dropshipper/store/products",
        headers=headers,
        json={"items": [{"product_id": prod_id, "selling_price": 1500}]},
    )
    assert imp.status_code in (200, 201), imp.text
    sp_list = await client.get("/api/v1/dropshipper/store/products", headers=headers)
    assert sp_list.status_code == 200
    sp_id = sp_list.json()["items"][0]["id"]
    pub_sp = await client.patch(
        f"/api/v1/dropshipper/store/products/{sp_id}",
        headers=headers,
        json={"is_active": True, "selling_price": 1500},
    )
    assert pub_sp.status_code == 200, pub_sp.text

    # Publish the store
    pub_store = await client.post("/api/v1/dropshipper/store/publish", headers=headers)
    assert pub_store.status_code == 200, pub_store.text
    store_slug = pub_store.json()["slug"]

    # 1) Starter plan: blocked (403 plan_upgrade_required)
    starter_list = await client.get("/api/v1/dropshipper/store/funnels", headers=headers)
    assert starter_list.status_code == 200
    assert starter_list.json()["allow_landing_funnel"] is False
    blocked = await client.post(
        "/api/v1/dropshipper/store/funnels",
        headers=headers,
        json={"title": "Blocked Starter Funnel", "product_id": prod_id},
    )
    assert blocked.status_code == 403

    # 2) Grant Growth plan (cap = 5 funnels)
    growth_plan = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "growth")
    )
    assert growth_plan is not None
    grant_g = await client.post(
        f"/api/v1/admin/dropshipping/partners/{_profile_id}/subscription/grant",
        headers=auth_headers,
        json={"plan_id": str(growth_plan.id), "duration_days": 30, "reason": "test growth grant"},
    )
    assert grant_g.status_code == 200, grant_g.text

    created_ids: list[str] = []
    for i in range(5):
        res = await client.post(
            "/api/v1/dropshipper/store/funnels",
            headers=headers,
            json={
                "title": f"Growth Funnel {i + 1}",
                "product_id": prod_id,
                "status": "published" if i == 0 else "draft",
                "config": {
                    "hero": {"headline": f"Special Offer {i + 1}", "cta_text": "Order Now"},
                    "benefits": [{"title": "Fast COD", "description": "All over BD"}],
                    "reviews": [{"author": "Rahim", "rating": 5, "comment": "Great!"}],
                    "faq": [{"question": "COD?", "answer": "Yes!"}],
                },
            },
        )
        assert res.status_code == 201, res.text
        created_ids.append(res.json()["id"])

    # 6th funnel on Growth must fail with 403 plan_limit_reached
    sixth = await client.post(
        "/api/v1/dropshipper/store/funnels",
        headers=headers,
        json={"title": "Growth Funnel 6", "product_id": prod_id},
    )
    assert sixth.status_code == 403

    # Public fetch of published funnel #1 works and includes product + custom config
    first_slug = (
        await client.get(f"/api/v1/dropshipper/store/funnels/{created_ids[0]}", headers=headers)
    ).json()["slug"]
    pub_funnel = await client.get(f"/api/v1/public/stores/{store_slug}/funnels/{first_slug}")
    assert pub_funnel.status_code == 200, pub_funnel.text
    pf = pub_funnel.json()
    assert pf["funnel"]["config"]["hero"]["headline"] == "Special Offer 1"
    assert pf["product"]["product_id"] == prod_id

    # 3) Grant Business plan (unlimited) -> 6th funnel succeeds
    biz_plan = await db_session.scalar(
        select(DropshipperPlan).where(DropshipperPlan.slug == "business")
    )
    assert biz_plan is not None
    grant_b = await client.post(
        f"/api/v1/admin/dropshipping/partners/{_profile_id}/subscription/grant",
        headers=auth_headers,
        json={"plan_id": str(biz_plan.id), "duration_days": 30, "reason": "test biz grant"},
    )
    assert grant_b.status_code == 200, grant_b.text
    sixth_ok = await client.post(
        "/api/v1/dropshipper/store/funnels",
        headers=headers,
        json={"title": "Business Funnel 6", "product_id": prod_id},
    )
    assert sixth_ok.status_code == 201, sixth_ok.text

    # Delete a funnel
    deleted = await client.delete(
        f"/api/v1/dropshipper/store/funnels/{created_ids[-1]}", headers=headers
    )
    assert deleted.status_code == 204


async def test_faqs_page_nested_dropdown_nav_section_style_and_newsletter_capture(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    headers, _profile_id, _user_id = await _setup_approved_partner(
        client,
        auth_headers,
        db_session,
        phone="01788002202",
        email="builder.up@example.com",
        shop_name="Builder Upgrade Shop",
    )

    st_res = await client.get("/api/v1/dropshipper/store", headers=headers)
    assert st_res.status_code == 200, st_res.text

    # 1) Draft auto-includes /faqs as a first-class managed page
    draft_res = await client.get("/api/v1/dropshipper/store/builder/draft", headers=headers)
    assert draft_res.status_code == 200, draft_res.text
    draft = draft_res.json()
    page_keys = {p["page_key"] for p in draft["pages"]}
    assert "faqs" in page_keys

    # 2) Save draft with newsletter_capture section, per-section style, and page SEO meta
    home_page = next(p for p in draft["pages"] if p["page_key"] == "home")
    home_page["seo_config"] = {
        "meta_title": "Builder Upgrade Home",
        "meta_description": "Best multi-category deals",
        "og_image_url": "/media/og.png",
    }
    home_page["sections"].append(
        {
            "id": "lead_capture_1",
            "type": "newsletter_capture",
            "variant": "card",
            "enabled": True,
            "settings": {
                "title": "Join VIP List",
                "subtitle": "Get 10% off",
                "button_text": "Subscribe",
                "collect_phone": True,
            },
            "blocks": [],
            "style": {
                "padding_y": "lg",
                "bg_color": "#f1f5f9",
                "text_color": "#0f172a",
                "heading_size": "lg",
                "heading_weight": "extrabold",
                "text_align": "center",
            },
        }
    )
    pages_payload = [{k: v for k, v in p.items() if k != "id"} for p in draft["pages"]]
    save_res = await client.put(
        "/api/v1/dropshipper/store/builder/draft",
        headers=headers,
        json={"pages": pages_payload},
    )
    assert save_res.status_code == 200, save_res.text
    saved_home = next(p for p in save_res.json()["pages"] if p["page_key"] == "home")
    saved_nl = next(s for s in saved_home["sections"] if s["id"] == "lead_capture_1")
    assert saved_nl["type"] == "newsletter_capture"
    assert saved_nl["style"]["bg_color"] == "#f1f5f9"
    assert saved_nl["style"]["text_align"] == "center"

    # 3) Nested dropdown navbar links preserved & sanitized
    nav_res = await client.patch(
        "/api/v1/dropshipper/store",
        headers=headers,
        json={
            "navbar_config": {
                "links": [
                    {
                        "label": "Shop",
                        "label_en": "Shop",
                        "label_bn": "শপ",
                        "href": "/products",
                        "children": [
                            {
                                "label": "FAQs",
                                "label_en": "FAQs",
                                "label_bn": "প্রশ্নোত্তর",
                                "href": "/faqs",
                            },
                            {
                                "label": "About",
                                "label_en": "About",
                                "label_bn": "আমাদের সম্পর্কে",
                                "href": "/about",
                            },
                        ],
                    }
                ],
                "show_search": True,
                "show_cart": True,
                "sticky": True,
            }
        },
    )
    assert nav_res.status_code == 200, nav_res.text
    links = nav_res.json()["navbar_config"]["links"]
    assert len(links) == 1
    assert len(links[0]["children"]) == 2
    assert links[0]["children"][0]["href"] == "/faqs"

    # 4) Public newsletter subscribe & partner list
    from app.models.dropshipper_store import DropshipperStore

    store_slug = st_res.json()["slug"]
    store_row = await db_session.scalar(
        select(DropshipperStore).where(DropshipperStore.slug == store_slug)
    )
    assert store_row is not None
    store_row.is_published = True
    await db_session.commit()

    sub_res = await client.post(
        f"/api/v1/public/stores/{store_slug}/newsletter",
        json={
            "name": "Karim",
            "email": "karim@example.com",
            "phone": "01711002233",
            "source_page": "/",
        },
    )
    assert sub_res.status_code == 201, sub_res.text
    assert sub_res.json()["subscribed"] is True

    # Duplicate subscribe is idempotent (no error)
    dup_res = await client.post(
        f"/api/v1/public/stores/{store_slug}/newsletter",
        json={"email": "karim@example.com"},
    )
    assert dup_res.status_code == 201
    assert dup_res.json()["subscribed"] is True

    leads_res = await client.get(
        "/api/v1/dropshipper/store/newsletter-subscribers", headers=headers
    )
    assert leads_res.status_code == 200
    assert leads_res.json()["total"] == 1
    assert leads_res.json()["items"][0]["email"] == "karim@example.com"
