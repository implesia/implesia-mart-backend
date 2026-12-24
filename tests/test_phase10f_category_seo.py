"""Phase 10F regression tests: category SEO content (appendix + dynamic fallback + admin edit),
blog related_category_slugs, and read-only stale-price / missing-link dry-run audit."""

from __future__ import annotations

import json

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.blogs.posts import BlogPost
from app.models.category import Category
from app.models.product import Product
from app.services.category_seo_seed import audit_phase10f_seo_gaps


async def test_phase10f_category_seo_appendix_custom_and_fallback(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    # 1. Create one category from each current top-level group + a brand-new custom category
    for slug, name in [
        ("home-applinces", "Home Applinces"),
        ("kitchen-appliances", "Kitchen Appliances"),
        ("electronics-gadgets", "Electronics & Gadgets"),
        ("healthcare", "Healthcare"),
        ("smart-fitness", "Smart Fitness"),
    ]:
        res = await client.post(
            "/api/v1/admin/categories",
            headers=auth_headers,
            data={"payload": json.dumps({"name": name, "slug": slug})},
        )
        assert res.status_code == 201, res.text

    # 2. Public tree exposes resolved appendix copy for current categories & safe fallback for new
    tree_res = await client.get("/api/v1/categories/tree")
    assert tree_res.status_code == 200, tree_res.text
    by_slug = {item["slug"]: item for item in tree_res.json()["items"]}

    assert by_slug["home-applinces"]["meta_title"] == (
        "Home Appliances Price in Bangladesh | Implesia Mart"
    )
    assert "রুম হিটার" in by_slug["home-applinces"]["seo_content"]["intro_bn"]
    assert len(by_slug["home-applinces"]["seo_content"]["faqs"]) >= 2

    assert "বডি বেল্ট" in by_slug["healthcare"]["meta_description"]
    assert "সাইজ চার্ট" in by_slug["healthcare"]["seo_content"]["buying_guide_bn"]

    # Brand-new category gets a category-driven fallback with no code change
    sf = by_slug["smart-fitness"]
    assert sf["meta_title"] == "Smart Fitness Price in Bangladesh | Implesia Mart"
    assert "Smart Fitness" in sf["meta_description"]
    assert "Smart Fitness" in sf["seo_content"]["intro_en"]
    assert "Smart Fitness" in sf["seo_content"]["buying_guide_bn"]
    assert len(sf["seo_content"]["faqs"]) >= 2

    # 3. Admin can edit custom BN/EN intro, buying guide, and FAQ per category
    sf_id = sf["id"]
    upd_res = await client.patch(
        f"/api/v1/admin/categories/{sf_id}",
        headers=auth_headers,
        data={
            "payload": json.dumps(
                {
                    "meta_title": "Smart Fitness Gear BD | Implesia Mart",
                    "seo_content": {
                        "intro_bn": "স্মার্ট ফিটনেস পণ্যের নতুন সংগ্রহ।",
                        "intro_en": "Custom smart fitness intro.",
                        "buying_guide_bn": "সঠিক সাইজ ও ওজন দেখে নিন।",
                        "buying_guide_en": "Pick the right weight and grip.",
                        "faqs": [
                            {
                                "q_bn": "ওয়ারেন্টি আছে?",
                                "a_bn": "নির্দিষ্ট পণ্যে ওয়ারেন্টি আছে।",
                                "q_en": "Is warranty included?",
                                "a_en": "Selected items include warranty.",
                            }
                        ],
                    },
                }
            )
        },
    )
    assert upd_res.status_code == 200, upd_res.text

    detail_res = await client.get("/api/v1/categories/smart-fitness")
    assert detail_res.status_code == 200, detail_res.text
    detail = detail_res.json()
    assert detail["meta_title"] == "Smart Fitness Gear BD | Implesia Mart"
    assert detail["seo_content"]["intro_en"] == "Custom smart fitness intro."
    assert detail["seo_content"]["faqs"][0]["q_en"] == "Is warranty included?"


async def test_phase10f_blog_related_categories_and_dry_run_audit(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Seed a category, a product with a stale hardcoded price, and a blog post
    cat = Category(slug="room-heater", name="Room Heater", is_active=True)
    empty_cat = Category(slug="empty-demo", name="Empty Demo", is_active=True)
    db_session.add_all([cat, empty_cat])
    await db_session.flush()

    cats_res = await client.get("/api/v1/admin/pages/blogs/categories", headers=auth_headers)
    assert cats_res.status_code == 200, cats_res.text
    blog_cats = cats_res.json().get("items") or []
    if not blog_cats:
        put_cat = await client.patch(
            "/api/v1/admin/pages/blogs/categories",
            headers=auth_headers,
            json={
                "is_active": True,
                "items": [{"label": "Guides", "is_active": True}],
            },
        )
        assert put_cat.status_code == 200, put_cat.text
        blog_cats = put_cat.json()["items"]
    blog_cat_id = blog_cats[0]["id"]

    prod = Product(
        slug="nova-kettle-22l",
        title="NOVA 2.2L Electric Kettle",
        price=820,
        status="available",
        published=True,
        category_id=cat.id,
        content={
            "description": "স্টেইনলেস স্টিল কেটলি মাত্র ৳৭৩৫ টাকায়!",
            "seo": {"title": "NOVA Kettle", "description": "দাম ৳৭৩৫।"},
        },
    )
    db_session.add(prod)

    # Create a blog post WITH related_category_slugs via admin API
    create_res = await client.post(
        "/api/v1/admin/pages/blogs/posts",
        headers=auth_headers,
        json={
            "slug": "best-room-heater-bd",
            "title": "সেরা Room Heater কেনার গাইড",
            "excerpt": "শীতে সেরা room heater বেছে নিন।",
            "category_id": blog_cat_id,
            "cover_image": "/images/common/logo.png",
            "cover_alt": "Room heater guide",
            "related_category_slugs": ["room-heater"],
            "related_product_slugs": ["nova-kettle-22l"],
            "blocks": [{"type": "paragraph", "text": "Room heater buying tips."}],
        },
    )
    assert create_res.status_code == 201, create_res.text
    assert create_res.json()["related_category_slugs"] == ["room-heater"]

    # Also insert a legacy blog post with NO related categories/products
    import uuid as _uuid

    legacy_post = BlogPost(
        slug="legacy-room-heater-post",
        title="Room Heater Guide Legacy",
        excerpt="Room heater overview",
        category_id=_uuid.UUID(blog_cat_id),
        cover_image="/images/common/logo.png",
        is_active=True,
        related_category_slugs=[],
        related_product_slugs=[],
    )
    db_session.add(legacy_post)
    await db_session.commit()

    # Dry-run audit detects stale price, missing blog links, and empty category without edits
    report = await audit_phase10f_seo_gaps(db_session)
    assert any(
        p["slug"] == "nova-kettle-22l"
        and p["live_price"] == 820
        and 735 in p["stale_in_description"]
        and 735 in p["stale_in_seo_description"]
        for p in report["stale_price_products"]
    )
    assert any(
        b["slug"] == "legacy-room-heater-post" and "room-heater" in b["suggested_category_slugs"]
        for b in report["missing_blog_links"]
    )
    assert any(c["slug"] == "empty-demo" for c in report["empty_categories"])


def test_extract_hardcoded_prices_skips_non_price_clauses() -> None:
    from app.services.category_seo_seed import extract_hardcoded_prices

    assert extract_hardcoded_prices("ডেলিভারি চার্জ ৳৮০। ৳১০০০ অর্ডারে ফ্রি ডেলিভারি।") == []
    assert (
        extract_hardcoded_prices("Free delivery on orders over ৳1,000; shipping charge ৳80.") == []
    )
    assert extract_hardcoded_prices("NOVA 2.2L কেটলি মাত্র ৳৭৩৫। ডেলিভারি চার্জ ৳৮০।") == [735]
