"""Phase 9D tests: rich storefront section fields/blocks and bilingual menu labels."""

from __future__ import annotations

from app.schemas.dropshipper_store import (
    StoreFooterConfig,
    StoreNavbarConfig,
    sanitize_footer_config_for_read,
    sanitize_navbar_config_for_read,
)
from app.services.storefront_section_registry import validate_page_sections


def test_announcement_bar_and_reviews_blocks_validate_cleanly() -> None:
    sections = validate_page_sections(
        [
            {
                "id": "notice_1",
                "type": "announcement_bar",
                "variant": "default",
                "enabled": True,
                "settings": {
                    "text": "ফ্রি ডেলিভারি চলছে!",
                    "text_en": "Free delivery nationwide!",
                    "bg_color": "#0b5e56",
                    "text_color": "#ffffff",
                    "link": {"kind": "page_ref", "value": "/products"},
                },
                "blocks": [],
            },
            {
                "id": "reviews_1",
                "type": "real_reviews",
                "variant": "grid",
                "enabled": True,
                "settings": {"title": "কাস্টমার রিভিউ", "limit": 6},
                "blocks": [
                    {
                        "id": "rev-1",
                        "reviewer_name": "Rafiqul Islam",
                        "rating": 5,
                        "comment": "অসাধারণ প্রোডাক্ট, দ্রুত ডেলিভারি পেয়েছি।",
                        "image_url": "/media/stores/demo/review-1.webp",
                    }
                ],
            },
        ],
        page_type="home",
        max_sections=20,
    )
    assert len(sections) == 2
    assert sections[0]["settings"]["text_en"] == "Free delivery nationwide!"
    assert sections[0]["settings"]["bg_color"] == "#0b5e56"
    assert sections[0]["settings"]["text_color"] == "#ffffff"
    assert len(sections[1]["blocks"]) == 1
    assert sections[1]["blocks"][0]["reviewer_name"] == "Rafiqul Islam"
    assert sections[1]["blocks"][0]["rating"] == 5
    assert sections[1]["blocks"][0]["image_url"] == "/media/stores/demo/review-1.webp"


def test_store_nav_and_footer_preserve_bilingual_labels() -> None:
    nav = StoreNavbarConfig.model_validate(
        {
            "links": [
                {
                    "label": "Products",
                    "label_bn": "সকল পণ্য",
                    "label_en": "All Products",
                    "href": "/products",
                }
            ]
        }
    )
    sanitized_nav = sanitize_navbar_config_for_read(nav.model_dump())
    assert sanitized_nav is not None
    assert sanitized_nav["links"][0]["label_bn"] == "সকল পণ্য"
    assert sanitized_nav["links"][0]["label_en"] == "All Products"
    assert sanitized_nav["links"][0]["href"] == "/products"

    footer = StoreFooterConfig.model_validate(
        {
            "quick_links": [
                {
                    "label": "About",
                    "label_bn": "আমাদের সম্পর্কে",
                    "label_en": "About Us",
                    "href": "/about",
                }
            ]
        }
    )
    sanitized_footer = sanitize_footer_config_for_read(footer.model_dump())
    assert sanitized_footer is not None
    assert sanitized_footer["quick_links"][0]["label_bn"] == "আমাদের সম্পর্কে"
    assert sanitized_footer["quick_links"][0]["label_en"] == "About Us"
