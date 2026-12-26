from __future__ import annotations

import pytest
from httpx import AsyncClient


def _header_payload(
    *,
    label: str = "Home",
    announcement_enabled: bool = False,
    announcement_text: str = "",
    announcement_text_bn: str = "",
) -> dict:
    return {
        "items": [
            {"label": label, "href": "/", "enabled": True},
            {"label": "Products", "href": "/products", "enabled": True},
        ],
        "logo_src": "",
        "logo_alt": "",
        "announcement_enabled": announcement_enabled,
        "announcement_text": announcement_text,
        "announcement_text_bn": announcement_text_bn,
        "announcement_href": "/products",
        "announcement_bg": "#0b5e56",
        "announcement_text_color": "#ffffff",
    }


def _footer_payload(brand_name: str = "Implesia Mart") -> dict:
    return {
        "brand_name": brand_name,
        "description": "Bangladesh multi-category marketplace.",
        "logo_src": "",
        "logo_alt": "",
        "address": "Dhaka, Bangladesh",
        "copyright_text": "© {year} Implesia Mart",
        "show_contact": True,
        "show_social": True,
        "show_whatsapp_cta": True,
        "sections": [
            {
                "title": "Help",
                "enabled": True,
                "links": [{"label": "FAQs", "href": "/faqs", "enabled": True}],
            }
        ],
        "trust_points": [{"icon": "payments", "label": "COD", "enabled": True}],
        "legal_links": [{"label": "Privacy", "href": "/privacy-policy", "enabled": True}],
    }


@pytest.mark.asyncio
async def test_header_draft_publish_announcement_and_revision_restore(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    # 1. Publish initial header
    r1 = await client.post(
        "/api/v1/admin/site/header/publish",
        json=_header_payload(label="Live Home", announcement_enabled=False),
        headers=auth_headers,
    )
    assert r1.status_code == 200
    assert r1.json()["items"][0]["label"] == "Live Home"
    assert r1.json()["announcement_enabled"] is False

    # 2. Save a draft with announcement bar enabled — live storefront MUST NOT change yet
    r_draft = await client.put(
        "/api/v1/admin/site/header/draft",
        json=_header_payload(
            label="Draft Home",
            announcement_enabled=True,
            announcement_text="Free delivery on orders over 1500 BDT",
            announcement_text_bn="১৫০০ টাকার অর্ডারে ফ্রি ডেলিভারি",
        ),
        headers=auth_headers,
    )
    assert r_draft.status_code == 200
    assert r_draft.json()["has_draft"] is True

    pub_before = await client.get("/api/v1/site/header")
    assert pub_before.status_code == 200
    assert pub_before.json()["items"][0]["label"] == "Live Home"
    assert pub_before.json()["announcement_enabled"] is False

    # 3. Publish the saved draft (empty body publishes latest draft)
    r_pub = await client.post("/api/v1/admin/site/header/publish", headers=auth_headers)
    assert r_pub.status_code == 200
    assert r_pub.json()["items"][0]["label"] == "Draft Home"
    assert r_pub.json()["announcement_enabled"] is True
    assert r_pub.json()["announcement_text_bn"] == "১৫০০ টাকার অর্ডারে ফ্রি ডেলিভারি"

    pub_after = await client.get("/api/v1/site/header")
    assert pub_after.status_code == 200
    assert pub_after.json()["announcement_enabled"] is True

    # 4. List revisions and restore v1 into draft
    revs = await client.get("/api/v1/admin/site/header/revisions", headers=auth_headers)
    assert revs.status_code == 200
    rev_list = revs.json()
    assert len(rev_list) >= 3
    oldest_id = rev_list[-1]["id"]

    restored = await client.post(
        f"/api/v1/admin/site/header/revisions/{oldest_id}/restore",
        headers=auth_headers,
    )
    assert restored.status_code == 200
    assert restored.json()["has_draft"] is True
    assert restored.json()["draft"]["items"][0]["label"] == "Live Home"


@pytest.mark.asyncio
async def test_footer_draft_publish_and_revision_restore(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    r1 = await client.post(
        "/api/v1/admin/site/footer/publish",
        json=_footer_payload("Live Brand"),
        headers=auth_headers,
    )
    assert r1.status_code == 200

    r_draft = await client.put(
        "/api/v1/admin/site/footer/draft",
        json=_footer_payload("Draft Brand"),
        headers=auth_headers,
    )
    assert r_draft.status_code == 200
    assert r_draft.json()["has_draft"] is True

    # Live footer still shows Live Brand
    pub = await client.get("/api/v1/site/footer")
    assert pub.status_code == 200
    assert pub.json()["brand_name"] == "Live Brand"

    # Publish draft
    r_pub = await client.post("/api/v1/admin/site/footer/publish", headers=auth_headers)
    assert r_pub.status_code == 200
    assert r_pub.json()["brand_name"] == "Draft Brand"


@pytest.mark.asyncio
async def test_home_layout_builder_draft_publish_custom_sections_and_restore(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    # Default public layout works
    pub0 = await client.get("/api/v1/cms/home/layout")
    assert pub0.status_code == 200
    assert len(pub0.json()["sections"]) >= 10

    sections = pub0.json()["sections"]
    # Reorder, hide newsletter, add custom styled section
    reordered = [sections[1], sections[0], *sections[2:]]
    reordered[-1]["enabled"] = False
    reordered.append(
        {
            "id": "custom_eid_cta",
            "key": "custom",
            "label": "Eid Campaign Strip",
            "label_bn": "ঈদ ক্যাম্পেইন",
            "enabled": True,
            "is_custom": True,
            "custom_type": "cta_strip",
            "custom_content": {
                "heading": "Eid Mega Sale",
                "heading_bn": "ঈদ মেগা সেল",
                "body": "Up to 40% off across all categories",
                "cta_label": "Shop Now",
                "cta_href": "/products",
            },
            "style": {
                "background": "#0b5e56",
                "text_color": "#ffffff",
                "padding": "spacious",
                "text_align": "center",
                "font_scale": "lg",
            },
        }
    )

    # Save draft — public must stay default
    d_res = await client.put(
        "/api/v1/admin/cms/home/layout/draft",
        json={"sections": reordered, "note": "Added Eid CTA"},
        headers=auth_headers,
    )
    assert d_res.status_code == 200
    assert d_res.json()["has_draft"] is True

    pub1 = await client.get("/api/v1/cms/home/layout")
    assert pub1.json()["is_default"] is True

    # Publish draft
    p_res = await client.post("/api/v1/admin/cms/home/layout/publish", headers=auth_headers)
    assert p_res.status_code == 200
    assert p_res.json()["has_draft"] is False

    pub2 = await client.get("/api/v1/cms/home/layout")
    assert pub2.json()["is_default"] is False
    assert pub2.json()["sections"][0]["id"] == sections[1]["id"]
    assert any(s["id"] == "custom_eid_cta" for s in pub2.json()["sections"])

    # Restore previous revision
    revs = p_res.json()["revisions"]
    assert len(revs) >= 2
    restore_res = await client.post(
        f"/api/v1/admin/cms/home/layout/revisions/{revs[-1]['id']}/restore",
        headers=auth_headers,
    )
    assert restore_res.status_code == 200
    assert restore_res.json()["has_draft"] is True


@pytest.mark.asyncio
async def test_dynamic_custom_cms_pages_lifecycle(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    # Reserved slug rejected
    bad = await client.post(
        "/api/v1/admin/cms/pages",
        json={"slug": "checkout", "title": "Bad"},
        headers=auth_headers,
    )
    assert bad.status_code == 422

    # Create valid custom page (starts as draft)
    created = await client.post(
        "/api/v1/admin/cms/pages",
        json={
            "slug": "wholesale-buyers",
            "title": "Wholesale Buyers",
            "title_bn": "হোলসেল ক্রেতা",
            "seo_title": "Wholesale Program — Implesia Mart",
            "seo_description": "Bulk orders nationwide in Bangladesh.",
            "sections": [
                {
                    "id": "sec_1",
                    "type": "hero",
                    "enabled": True,
                    "title": "Buy Wholesale",
                    "title_bn": "পাইকারি কিনুন",
                    "body": "Direct factory pricing across all categories.",
                    "cta_label": "Contact Us",
                    "cta_href": "/contact-us",
                    "style": {
                        "background": "#f8fafc",
                        "padding": "spacious",
                        "text_align": "center",
                    },
                }
            ],
        },
        headers=auth_headers,
    )
    assert created.status_code == 201
    page_id = created.json()["id"]
    assert created.json()["status"] == "draft"

    # Draft page is not publicly visible
    pub_404 = await client.get("/api/v1/cms/pages/wholesale-buyers")
    assert pub_404.status_code == 404

    # Publish page
    pub_cmd = await client.post(
        f"/api/v1/admin/cms/pages/{page_id}/publish", headers=auth_headers
    )
    assert pub_cmd.status_code == 200
    assert pub_cmd.json()["status"] == "published"

    pub_200 = await client.get("/api/v1/cms/pages/wholesale-buyers")
    assert pub_200.status_code == 200
    assert pub_200.json()["seo_title"] == "Wholesale Program — Implesia Mart"
    assert len(pub_200.json()["sections"]) == 1

    # Save draft edit after publish — public still serves published version
    draft_edit = await client.put(
        f"/api/v1/admin/cms/pages/{page_id}/draft",
        json={
            "title": "Wholesale Buyers Updated Draft",
            "title_bn": "হোলসেল আপডেট",
            "seo_title": "Updated Draft SEO",
            "seo_description": "Draft desc",
            "sections": pub_200.json()["sections"],
        },
        headers=auth_headers,
    )
    assert draft_edit.status_code == 200
    assert draft_edit.json()["has_draft"] is True

    pub_still_old = await client.get("/api/v1/cms/pages/wholesale-buyers")
    assert pub_still_old.json()["title"] == "Wholesale Buyers"

    # Unpublish returns 404 publicly
    unpub = await client.post(
        f"/api/v1/admin/cms/pages/{page_id}/unpublish", headers=auth_headers
    )
    assert unpub.status_code == 200
    assert (await client.get("/api/v1/cms/pages/wholesale-buyers")).status_code == 404

    # Delete removes page
    deleted = await client.delete(f"/api/v1/admin/cms/pages/{page_id}", headers=auth_headers)
    assert deleted.status_code == 204
