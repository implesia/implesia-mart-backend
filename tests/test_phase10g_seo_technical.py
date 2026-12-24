"""Phase 10G technical SEO backend tests."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.category import Category
from app.models.product import Product
from app.models.site_footer import SiteFooter
from app.models.site_header import SiteHeader
from app.services.seo_technical_audit import (
    audit_phase10g_seo,
    fix_home_appliances_category_slug,
)


@pytest.mark.asyncio
async def test_site_contact_address_and_opening_hours_default_empty_and_editable(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    # Default public contact never invents an address or opening hours
    pub_default = await client.get("/api/v1/site/contact")
    assert pub_default.status_code == 200
    body_default = pub_default.json()
    assert body_default["address"] == ""
    assert body_default["opening_hours"] == ""

    # Admin updates address & opening hours
    put_res = await client.put(
        "/api/v1/admin/site/contact",
        headers=auth_headers,
        json={
            "phone": "01700000000",
            "whatsapp": "01700000000",
            "email": "support@example.com",
            "address": "House 12, Road 5, Dhanmondi, Dhaka",
            "opening_hours": "Sat–Thu, 10:00 AM – 8:00 PM",
        },
    )
    assert put_res.status_code == 200, put_res.text
    updated = put_res.json()
    assert updated["address"] == "House 12, Road 5, Dhanmondi, Dhaka"
    assert updated["opening_hours"] == "Sat–Thu, 10:00 AM – 8:00 PM"

    pub_after = await client.get("/api/v1/site/contact")
    assert pub_after.status_code == 200
    assert pub_after.json()["address"] == "House 12, Road 5, Dhanmondi, Dhaka"
    assert pub_after.json()["opening_hours"] == "Sat–Thu, 10:00 AM – 8:00 PM"


@pytest.mark.asyncio
async def test_phase10g_audit_and_home_appliances_dry_run_idempotent(
    db_session: AsyncSession,
) -> None:
    cat_home = Category(slug="home-applinces", name="Home Applinces", is_active=True)
    cat_kettle = Category(slug="electric-kettle-2", name="Electric Kettle", is_active=True)
    cat_heater = Category(slug="room-heater", name="Room Heater", is_active=True)
    cat_knee = Category(slug="knee-supports", name="Knee Supports", is_active=True)
    db_session.add_all([cat_home, cat_kettle, cat_heater, cat_knee])
    await db_session.flush()

    db_session.add(
        SiteHeader(
            slug="main-test-10g",
            items=[
                {"label": "Electric Kettles", "href": "/products?category=electronics-2"},
                {"label": "Room Heaters", "href": "/products"},
                {"label": "Home Appliances", "href": "/products?category=home-applinces"},
            ],
        )
    )
    db_session.add(
        SiteFooter(
            slug="main-test-10g",
            sections=[
                {
                    "title": "Shop",
                    "enabled": True,
                    "links": [
                        {"label": "Electric Kettles", "href": "/products?category=electronics-2"},
                        {"label": "Home", "href": "/products?category=home-applinces"},
                    ],
                }
            ],
        )
    )
    db_session.add_all(
        [
            Product(
                slug="rfl-kooks-kettle",
                title="RFL KookS 1.8L Electric Kettle",
                price=1250,
                status="available",
                published=True,
                category_id=cat_kettle.id,
                content={
                    "specifications": [
                        {"title": "General", "rows": [{"label": "Brand", "value": "Vision"}]}
                    ]
                },
            ),
            Product(
                slug="tynor-knee-cap",
                title="Tynor Knee Cap Pair",
                price=450,
                status="available",
                published=True,
                category_id=cat_knee.id,
                content={
                    "specifications": [
                        {"title": "General", "rows": [{"label": "Brand", "value": "Knee Supports"}]}
                    ]
                },
            ),
        ]
    )
    await db_session.commit()

    report = await audit_phase10g_seo(db_session)
    assert any(
        x["label"] == "Electric Kettles"
        and x["suggested_href"] == "/products?category=electric-kettle-2"
        for x in report["wrong_category_links"]
    )
    assert any(
        x["label"] == "Room Heaters" and x["suggested_href"] == "/products?category=room-heater"
        for x in report["wrong_category_links"]
    )
    assert any(x["current_slug"] == "home-applinces" for x in report["misspelled_categories"])
    assert any(
        x["slug"] == "rfl-kooks-kettle" and "stored_brand_disagrees_with_title" in x["reasons"]
        for x in report["brand_mismatches"]
    )
    assert any(
        x["slug"] == "tynor-knee-cap" and "brand_equals_category_name" in x["reasons"]
        for x in report["brand_mismatches"]
    )

    # Dry-run does NOT mutate DB
    dry = await fix_home_appliances_category_slug(db_session, apply=False)
    assert dry["status"] == "ready"
    assert cat_home.slug == "home-applinces"

    # Apply renames & updates menu links, and a second run is idempotent
    applied = await fix_home_appliances_category_slug(db_session, apply=True)
    assert applied["status"] == "applied"
    assert cat_home.slug == "home-appliances"
    assert cat_home.name == "Home Appliances"

    again = await fix_home_appliances_category_slug(db_session, apply=True)
    assert again["status"] == "already_migrated"
