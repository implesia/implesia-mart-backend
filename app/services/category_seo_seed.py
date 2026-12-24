"""Phase 10F reusable category SEO content defaults, appendix seeds, and read-only audit helpers.

Never rewrites existing catalog product descriptions or blog bodies automatically.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.blogs.posts import BlogPost
from app.models.category import Category
from app.models.product import Product

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_PRICE_TOKEN_RE = re.compile(
    r"(?:৳\s*([0-9০-৯][0-9০-৯,]*)"
    r"|(?:BDT|Tk\.?)\s*([0-9০-৯][0-9০-৯,]*)"
    r"|([0-9০-৯][0-9০-৯,]*)\s*(?:টাকা|taka|tk\b))",
    re.IGNORECASE,
)

DEFAULT_CATEGORY_FAQS: list[dict[str, str]] = [
    {
        "q_bn": "ডেলিভারি কোথায় হয়?",
        "a_bn": "সারাদেশে ডেলিভারি হয়।",
        "q_en": "Where do you deliver?",
        "a_en": "We deliver nationwide across Bangladesh.",
    },
    {
        "q_bn": "ক্যাশ অন ডেলিভারি আছে?",
        "a_bn": "হ্যাঁ, সারাদেশে ক্যাশ অন ডেলিভারি সুবিধা আছে।",
        "q_en": "Is Cash on Delivery available?",
        "a_en": "Yes, Cash on Delivery is available nationwide.",
    },
]

# Appendix copy for current production categories (editable by admin at any time).
CATEGORY_SEO_APPENDIX: dict[str, dict[str, Any]] = {
    "home-applinces": {
        "meta_title": "Home Appliances Price in Bangladesh | Implesia Mart",
        "meta_description": (
            "ঘরের হিটার, ওয়াটার হিটারসহ হোম অ্যাপ্লায়েন্সের দাম ও মডেল দেখুন "
            "Implesia Mart-এ। সারাদেশে ডেলিভারি ও ক্যাশ অন ডেলিভারি।"
        ),
        "intro_bn": (
            "ইমপ্লেসিয়া মার্টের হোম অ্যাপ্লায়েন্স ক্যাটাগরিতে রুম হিটার ও ওয়াটার হিটার "
            "পাওয়া যায়। ঘরের আকার, ওয়াট আর নিরাপত্তা ফিচার মিলিয়ে মডেল বেছে নিন।"
        ),
        "intro_en": (
            "Explore room heaters, water heaters, and home appliances at Implesia Mart. "
            "Compare wattage, room size fit, and safety features with nationwide COD."
        ),
        "buying_guide_bn": "ঘরের আকার অনুযায়ী ওয়াট বেছে নিন। ওভারহিট প্রোটেকশন আর ওয়ারেন্টি দেখুন।",
        "buying_guide_en": (
            "Match wattage to your room size and check overheat protection and warranty."
        ),
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "room-heater": {
        "meta_title": "Room Heater Price in Bangladesh | Implesia Mart",
        "meta_description": (
            "রুম হিটারের দাম ও মডেল দেখুন Implesia Mart-এ। সারাদেশে ডেলিভারি ও ক্যাশ অন ডেলিভারি।"
        ),
        "intro_bn": (
            "শীতের আরামের জন্য বিভিন্ন ওয়াট ও মডেলের রুম হিটার দেখুন ইমপ্লেসিয়া মার্টে। "
            "সঠিক নিরাপত্তা ফিচারসহ আসল পণ্য পান সারাদেশে ক্যাশ অন ডেলিভারিতে।"
        ),
        "intro_en": (
            "Compare room heater models and live prices in Bangladesh at Implesia Mart "
            "with nationwide Cash on Delivery."
        ),
        "buying_guide_bn": (
            "ছোট ঘরের জন্য কম ওয়াট, বড় ঘরের জন্য বেশি ওয়াটের হিটার নিন। "
            "টিপ-ওভার আর ওভারহিট সুরক্ষা আছে কি না দেখুন।"
        ),
        "buying_guide_en": (
            "Pick lower wattage for compact rooms and higher wattage for larger spaces. "
            "Always look for tip-over and overheat protection."
        ),
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "water-heater": {
        "meta_title": "Water Heater Price in Bangladesh | Implesia Mart",
        "meta_description": (
            "ওয়াটার হিটারের দাম ও মডেল দেখুন Implesia Mart-এ। সারাদেশে ডেলিভারি ও ক্যাশ অন ডেলিভারি।"
        ),
        "intro_bn": (
            "বাসা ও পরিবারের প্রয়োজনে নির্ভরযোগ্য ওয়াটার হিটার ও গিজারের লাইভ দাম দেখুন ইমপ্লেসিয়া মার্টে।"
        ),
        "intro_en": (
            "Browse water heaters and geysers with live prices and nationwide COD at Implesia Mart."
        ),
        "buying_guide_bn": "কতজন ব্যবহার করবেন সেই অনুযায়ী লিটার বেছে নিন।",
        "buying_guide_en": (
            "Choose tank capacity (liters) based on how many people will use it daily."
        ),
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "kitchen-appliances": {
        "meta_title": "Kitchen Appliances Price in Bangladesh | Implesia Mart",
        "meta_description": (
            "কেটলি, কুকার, ব্লেন্ডারসহ কিচেন অ্যাপ্লায়েন্সের দাম দেখুন Implesia Mart-এ। সারাদেশে ক্যাশ অন ডেলিভারি।"
        ),
        "intro_bn": (
            "প্রতিদিনের রান্নাঘরের কাজ সহজ করতে ইলেকট্রিক কেটলি, ইন্ডাকশন ও "
            "ইনফ্রারেড কুকার এবং ব্লেন্ডারের লাইভ দাম দেখুন ইমপ্লেসিয়া মার্টে।"
        ),
        "intro_en": (
            "Shop electric kettles, induction and infrared cookers, and blenders "
            "at live prices with nationwide Cash on Delivery."
        ),
        "buying_guide_bn": ("পরিবারের সদস্যসংখ্যা আর ব্যবহারের ধরন দেখে কেটলি, কুকার বা ব্লেন্ডার বেছে নিন।"),
        "buying_guide_en": (
            "Choose kettle, cooker, or blender capacity based on family size and cooking habits."
        ),
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "electric-kettle": {
        "meta_title": "Electric Kettle Price in Bangladesh | Implesia Mart",
        "meta_description": ("স্টেইনলেস স্টিল ও গ্লাস ইলেকট্রিক কেটলির দাম দেখুন। সারাদেশে ক্যাশ অন ডেলিভারি।"),
        "intro_bn": (
            "দ্রুত পানি গরম করার জন্য স্টেইনলেস স্টিল ও গ্লাস বডির ইলেকট্রিক কেটলি দেখুন ইমপ্লেসিয়া মার্টে।"
        ),
        "intro_en": (
            "Compare stainless steel and glass electric kettles at live prices "
            "with nationwide Cash on Delivery."
        ),
        "buying_guide_bn": "স্টেইনলেস স্টিল টেকসই। গ্লাস কেটলিতে পানির পরিমাণ দেখা যায়।",
        "buying_guide_en": (
            "Stainless steel kettles are durable, while glass kettles show water level clearly."
        ),
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "induction-infrared-cooker": {
        "meta_title": "Infrared & Induction Cooker Price in BD | Implesia Mart",
        "meta_description": ("ইনফ্রারেড ও ইন্ডাকশন কুকারের দাম ও মডেল তুলনা করুন। ক্যাশ অন ডেলিভারি সারাদেশে।"),
        "intro_bn": ("সাশ্রয়ী ও নিরাপদ রান্নার জন্য ইনফ্রারেড ও ইন্ডাকশন কুকারের মডেল ও লাইভ দাম তুলনা করুন।"),
        "intro_en": (
            "Compare infrared and induction cookers at live prices in Bangladesh "
            "with nationwide Cash on Delivery."
        ),
        "buying_guide_bn": ("ইন্ডাকশন কুকারে ইন্ডাকশন-উপযোগী পাত্র লাগে। ইনফ্রারেড কুকারে সাধারণ পাত্রও চলে।"),
        "buying_guide_en": (
            "Induction cookers need induction-compatible cookware; "
            "infrared cookers work with regular flat-bottom pots."
        ),
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "blender": {
        "meta_title": "Blender Price in Bangladesh | Implesia Mart",
        "meta_description": (
            "ব্লেন্ডারের দাম ও মডেল দেখুন Implesia Mart-এ। সারাদেশে ডেলিভারি ও ক্যাশ অন ডেলিভারি।"
        ),
        "intro_bn": "মসলা, জুস ও স্মুদির জন্য শক্তিশালী মোটরযুক্ত ব্লেন্ডার দেখুন ইমপ্লেসিয়া মার্টে।",
        "intro_en": (
            "Explore blenders with live prices and nationwide Cash on Delivery at Implesia Mart."
        ),
        "buying_guide_bn": "জারের ধারণক্ষমতা আর মোটরের ওয়াট দেখে ব্লেন্ডার নিন।",
        "buying_guide_en": "Compare jar capacity and motor wattage before choosing a blender.",
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "electronics-gadgets": {
        "meta_title": "Electronics & Gadgets Price in Bangladesh | Implesia Mart",
        "meta_description": (
            "ডেস্ক অ্যাক্সেসরিজ ও গ্যাজেটের দাম দেখুন Implesia Mart-এ। সারাদেশে ডেলিভারি ও ক্যাশ অন ডেলিভারি।"
        ),
        "intro_bn": (
            "প্রতিদিনের ব্যবহারের ডেস্ক অ্যাক্সেসরিজ, এলইডি ডেস্ক ল্যাম্প ও প্রয়োজনীয় গ্যাজেটের লাইভ দাম দেখুন।"
        ),
        "intro_en": (
            "Browse desk accessories, LED desk lamps, and everyday electronics "
            "at live prices in Bangladesh."
        ),
        "buying_guide_bn": "ওয়ারেন্টি আর ব্যবহারের ধরন মিলিয়ে গ্যাজেট বেছে নিন।",
        "buying_guide_en": "Check warranty terms and match features to your daily use case.",
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
    "healthcare": {
        "meta_title": "Healthcare Products Price in Bangladesh | Implesia Mart",
        "meta_description": (
            "বডি বেল্ট, নি সাপোর্ট, অ্যাঙ্কেল সাপোর্টসহ হেলথকেয়ার পণ্যের দাম দেখুন "
            "Implesia Mart-এ। সারাদেশে ডেলিভারি ও ক্যাশ অন ডেলিভারি।"
        ),
        "intro_bn": (
            "বডি বেল্ট, নি সাপোর্ট, অ্যাঙ্কেল সাপোর্ট, রিস্ট সাপোর্টসহ বিভিন্ন হেলথকেয়ার ও "
            "সাপোর্ট পণ্যের লাইভ দাম দেখুন ইমপ্লেসিয়া মার্টে।"
        ),
        "intro_en": (
            "Browse body belts, knee supports, ankle supports, wrist braces, and "
            "healthcare essentials with nationwide Cash on Delivery."
        ),
        "buying_guide_bn": "সাইজ চার্ট দেখে সাপোর্ট বা বেল্ট নিন। চিকিৎসকের পরামর্শ লাগলে সেটা মেনে নিন।",
        "buying_guide_en": (
            "Check the size chart before ordering a support or belt, "
            "and follow professional medical advice when needed."
        ),
        "faqs": DEFAULT_CATEGORY_FAQS,
    },
}

_SLUG_ALIASES: dict[str, str] = {
    "home-appliances": "home-applinces",
    "induction-and-infrared-cooker": "induction-infrared-cooker",
    "electronics-and-gadgets": "electronics-gadgets",
}


def appendix_for_category(slug: str, name: str = "") -> dict[str, Any] | None:
    norm = (slug or "").strip().lower()
    canonical = _SLUG_ALIASES.get(norm, norm)
    if canonical in CATEGORY_SEO_APPENDIX:
        return CATEGORY_SEO_APPENDIX[canonical]
    low_name = (name or "").strip().lower()
    if "room heater" in low_name:
        return CATEGORY_SEO_APPENDIX["room-heater"]
    if "water heater" in low_name or "geyser" in low_name:
        return CATEGORY_SEO_APPENDIX["water-heater"]
    if "home appl" in low_name:
        return CATEGORY_SEO_APPENDIX["home-applinces"]
    if "kitchen appl" in low_name:
        return CATEGORY_SEO_APPENDIX["kitchen-appliances"]
    if "kettle" in low_name:
        return CATEGORY_SEO_APPENDIX["electric-kettle"]
    if "induction" in low_name or "infrared" in low_name:
        return CATEGORY_SEO_APPENDIX["induction-infrared-cooker"]
    if "blender" in low_name:
        return CATEGORY_SEO_APPENDIX["blender"]
    if "electronics" in low_name or "gadget" in low_name:
        return CATEGORY_SEO_APPENDIX["electronics-gadgets"]
    if "health" in low_name:
        return CATEGORY_SEO_APPENDIX["healthcare"]
    return None


def resolve_category_seo_fields(
    *,
    slug: str,
    name: str,
    meta_title: str,
    meta_description: str,
    seo_content: dict[str, Any] | None,
) -> tuple[str, str, dict[str, Any]]:
    """Resolve effective category meta_title, meta_description, and seo_content.

    Priority: admin-saved fields -> Phase 10F appendix seed -> generic category-driven fallback.
    """
    saved = seo_content if isinstance(seo_content, dict) else {}
    seed = appendix_for_category(slug, name) or {}
    clean_name = (name or slug).strip()

    eff_title = (meta_title or "").strip() or str(seed.get("meta_title") or "").strip()
    if not eff_title:
        eff_title = f"{clean_name} Price in Bangladesh | Implesia Mart"

    eff_desc = (meta_description or "").strip() or str(seed.get("meta_description") or "").strip()
    if not eff_desc:
        eff_desc = (
            f"{clean_name}-এর দাম ও মডেল দেখুন Implesia Mart-এ। সারাদেশে ডেলিভারি ও ক্যাশ অন ডেলিভারি।"
        )

    eff_content: dict[str, Any] = {
        "intro_bn": (
            str(saved.get("intro_bn") or "").strip()
            or str(seed.get("intro_bn") or "").strip()
            or (
                f"ইমপ্লেসিয়া মার্টের {clean_name} ক্যাটাগরিতে আসল পণ্য ও লাইভ দাম দেখুন। "
                "সারাদেশে ক্যাশ অন ডেলিভারি সুবিধা রয়েছে।"
            )
        ),
        "intro_en": (
            str(saved.get("intro_en") or "").strip()
            or str(seed.get("intro_en") or "").strip()
            or (
                f"Explore {clean_name} products and live prices in Bangladesh at "
                "Implesia Mart with nationwide Cash on Delivery."
            )
        ),
        "buying_guide_bn": (
            str(saved.get("buying_guide_bn") or "").strip()
            or str(seed.get("buying_guide_bn") or "").strip()
            or (
                f"{clean_name} কেনার আগে মডেল, স্পেসিফিকেশন, সাইজ বা ধারণক্ষমতা "
                "এবং ওয়ারেন্টি তথ্য মিলিয়ে নিন।"
            )
        ),
        "buying_guide_en": (
            str(saved.get("buying_guide_en") or "").strip()
            or str(seed.get("buying_guide_en") or "").strip()
            or (
                f"Compare specifications, capacity or sizing, and warranty details "
                f"before choosing from {clean_name}."
            )
        ),
        "faqs": (
            saved.get("faqs")
            if isinstance(saved.get("faqs"), list) and len(saved.get("faqs", [])) > 0
            else seed.get("faqs") or DEFAULT_CATEGORY_FAQS
        ),
    }
    return eff_title, eff_desc, eff_content


_CLAUSE_BREAK_RE = re.compile(r"[.।,;—–|\n!?]")
_NON_PRICE_CLAUSE_RE = re.compile(
    r"(?:ডেলিভারি|delivery|shipping|courier|কুরিয়ার|চার্জ|charge|ভাড়া|fee"
    r"|ফ্রি\s*ডেলিভারি|free\s*delivery|free\s*shipping|অর্ডারে|order\s*(?:of|above|over)"
    r"|সর্বনিম্ন|minimum|ছাড়|ডিসকাউন্ট|discount|save|সেভ|ক্যাশব্যাক|cashback"
    r"|অগ্রিম|advance|বুকিং|booking|voucher|ভাউচার|কুপন|coupon)",
    re.IGNORECASE,
)


def _enclosing_clause(text: str, start: int, end: int) -> str:
    left = 0
    for m in _CLAUSE_BREAK_RE.finditer(text, 0, start):
        left = m.end()
    m_right = _CLAUSE_BREAK_RE.search(text, end)
    right = m_right.start() if m_right else len(text)
    return text[left:right]


def extract_hardcoded_prices(text: str) -> list[int]:
    """Extract numeric product Taka prices mentioned in copy (supports EN & BN numerals).

    Skips non-price amounts such as delivery charges, free-delivery order thresholds,
    discounts, cashback, or advance/booking fees.
    """
    if not text:
        return []
    found: list[int] = []
    for match in _PRICE_TOKEN_RE.finditer(text):
        clause = _enclosing_clause(text, match.start(), match.end())
        if _NON_PRICE_CLAUSE_RE.search(clause):
            continue
        raw = next((g for g in match.groups() if g), "")
        digits = raw.translate(_BN_DIGITS).replace(",", "").strip()
        if not digits.isdigit():
            continue
        val = int(digits)
        if val >= 10:
            found.append(val)
    return found


async def audit_phase10f_seo_gaps(db: AsyncSession) -> dict[str, Any]:
    """Read-only dry-run audit for Phase 10F:
    1) Products whose saved description or seo_description mentions a stale hardcoded price.
    2) Blog posts missing related_category_slugs / related_product_slugs with topic suggestions.
    3) Active categories with 0 published products.
    """
    products = list(
        (await db.execute(select(Product).where(Product.published.is_(True)))).scalars()
    )
    categories = list(
        (await db.execute(select(Category).where(Category.is_active.is_(True)))).scalars()
    )
    posts = list((await db.execute(select(BlogPost).where(BlogPost.is_active.is_(True)))).scalars())

    stale_price_products: list[dict[str, Any]] = []
    for p in products:
        content = p.content if isinstance(p.content, dict) else {}
        desc = str(content.get("description") or "")
        seo_raw = content.get("seo")
        seo: dict[str, Any] = seo_raw if isinstance(seo_raw, dict) else {}
        seo_desc = str(seo.get("description") or "")
        desc_prices = [v for v in extract_hardcoded_prices(desc) if v != p.price]
        seo_prices = [v for v in extract_hardcoded_prices(seo_desc) if v != p.price]
        if desc_prices or seo_prices:
            stale_price_products.append(
                {
                    "id": str(p.id),
                    "slug": p.slug,
                    "title": p.title,
                    "live_price": p.price,
                    "stale_in_description": desc_prices,
                    "stale_in_seo_description": seo_prices,
                }
            )

    missing_blog_links: list[dict[str, Any]] = []
    for post in posts:
        has_cats = bool(post.related_category_slugs)
        has_prods = bool(post.related_product_slugs)
        if not has_cats or not has_prods:
            haystack = " ".join(
                [post.slug, post.title, post.excerpt, " ".join(post.tags or [])]
            ).lower()
            suggested_cats = [
                c.slug
                for c in categories
                if c.slug.replace("-", " ") in haystack or c.name.lower() in haystack
            ][:4]
            suggested_prods = [
                p.slug
                for p in products
                if any(
                    tok in p.title.lower() or tok in p.slug.lower()
                    for tok in (s.replace("-", " ") for s in suggested_cats)
                )
            ][:4]
            missing_blog_links.append(
                {
                    "slug": post.slug,
                    "title": post.title,
                    "has_related_categories": has_cats,
                    "has_related_products": has_prods,
                    "suggested_category_slugs": suggested_cats,
                    "suggested_product_slugs": suggested_prods,
                }
            )

    counts_by_cat: dict[Any, int] = {}
    for p in products:
        if p.category_id is not None:
            counts_by_cat[p.category_id] = counts_by_cat.get(p.category_id, 0) + 1
    empty_categories = [
        {"id": str(c.id), "slug": c.slug, "name": c.name}
        for c in categories
        if counts_by_cat.get(c.id, 0) == 0
    ]

    return {
        "stale_price_products": stale_price_products,
        "missing_blog_links": missing_blog_links,
        "empty_categories": empty_categories,
    }
