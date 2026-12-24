"""Phase 10G technical SEO audit & idempotent dry-run helpers.

Provides:
- Read-only audit of wrong category menu/footer links (Bug 1).
- Idempotent dry-run / opt-in repair for misspelled `home-applinces` -> `home-appliances` (Bug 3).
- Read-only brand mismatch audit (Bug 4) — never mutates existing products.
"""

from __future__ import annotations

import copy
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.category import Category
from app.models.product import Product
from app.models.site_footer import SiteFooter
from app.models.site_header import SiteHeader

KNOWN_BRANDS: tuple[str, ...] = (
    "RFL",
    "KookS",
    "Vision",
    "Tynor",
    "NOVA",
    "Miyako",
    "Walton",
    "Philips",
    "Panasonic",
    "Xiaomi",
    "Baseus",
    "Anker",
    "Remax",
    "Hoco",
    "Oraimo",
    "Prestige",
    "Singer",
    "Minister",
    "Gree",
    "Midea",
    "Conion",
    "Sharp",
    "Samsung",
    "LG",
    "Sony",
    "Vigo",
    "Kiam",
    "Jaipan",
    "Bajaj",
    "Havells",
)

_NON_CATEGORY_MENU_LABELS = frozenset(
    {
        "all products",
        "shop",
        "products",
        "সব প্রোডাক্ট",
        "সকল পণ্য",
        "সব পণ্য",
        "home",
        "হোম",
    }
)


def _norm_label(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\u0980-\u09ff]+", " ", (text or "").lower()).strip()
    return cleaned


def _singular_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for tok in _norm_label(text).split():
        if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            out.add(tok[:-1])
        else:
            out.add(tok)
    return out


def match_category_for_menu_label(label: str, categories: list[Category]) -> Category | None:
    """Match a menu/footer label (e.g. 'Electric Kettles', 'Room Heaters') to a Category."""
    norm = _norm_label(label)
    if not norm or norm in _NON_CATEGORY_MENU_LABELS:
        return None
    label_tokens = _singular_tokens(label)
    if not label_tokens:
        return None

    best: tuple[int, Category] | None = None
    for cat in categories:
        cat_norm = _norm_label(cat.name)
        slug_norm = _norm_label(cat.slug.replace("-", " "))
        if norm in (cat_norm, slug_norm):
            return cat
        cat_tokens = _singular_tokens(cat.name)
        if cat_tokens and cat_tokens == label_tokens:
            score = 100
        elif cat_tokens and label_tokens.issubset(cat_tokens):
            score = 80
        else:
            continue
        if best is None or score > best[0]:
            best = (score, cat)
    return best[1] if best is not None else None


def _extract_category_param(href: str) -> tuple[bool, str | None]:
    """Return (is_products_path, category_slug_or_none)."""
    parts = urlsplit((href or "").strip())
    if parts.path != "/products":
        return False, None
    vals = parse_qs(parts.query).get("category") or []
    return True, (vals[0].strip() if vals and vals[0].strip() else None)


def _extract_stored_brand(product: Product) -> str:
    content = product.content if isinstance(product.content, dict) else {}
    direct = str(content.get("brand") or "").strip()
    if direct:
        return direct
    specs = content.get("specifications")
    if isinstance(specs, list):
        for group in specs:
            if not isinstance(group, dict):
                continue
            rows_raw = group.get("rows")
            rows: list[Any] = rows_raw if isinstance(rows_raw, list) else []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                lbl = str(row.get("label") or "").strip().lower()
                if lbl in {"brand", "ব্র্যান্ড", "brand name", "manufacturer"}:
                    val = str(row.get("value") or "").strip()
                    if val:
                        return val
    return ""


def detect_title_brands(title: str) -> list[str]:
    hits: list[str] = []
    for brand in KNOWN_BRANDS:
        if re.search(rf"\b{re.escape(brand)}\b", title or "", re.IGNORECASE):
            hits.append(brand)
    return hits


async def audit_phase10g_seo(db: AsyncSession) -> dict[str, Any]:
    """Read-only Phase 10G technical SEO audit (menu links, misspelled categories, brands)."""
    categories = list(
        (await db.execute(select(Category).where(Category.is_active.is_(True)))).scalars()
    )
    cat_by_id = {c.id: c for c in categories}
    cat_by_slug = {c.slug.lower(): c for c in categories}

    # 1. Wrong category links in saved header and footer menus
    wrong_category_links: list[dict[str, Any]] = []
    headers = list((await db.execute(select(SiteHeader))).scalars())
    for hdr in headers:
        for idx, item in enumerate(hdr.items or []):
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()
            href = str(item.get("href") or "").strip()
            is_prod, cur_slug = _extract_category_param(href)
            if not is_prod:
                continue
            matched = match_category_for_menu_label(label, categories)
            if matched and (cur_slug or "").lower() != matched.slug.lower():
                wrong_category_links.append(
                    {
                        "source": "site_header",
                        "slug": hdr.slug,
                        "index": idx,
                        "label": label,
                        "current_href": href,
                        "suggested_href": f"/products?category={matched.slug}",
                        "matched_category": matched.name,
                    }
                )
            elif cur_slug and cur_slug.lower() not in cat_by_slug:
                wrong_category_links.append(
                    {
                        "source": "site_header",
                        "slug": hdr.slug,
                        "index": idx,
                        "label": label,
                        "current_href": href,
                        "suggested_href": None,
                        "reason": "target_category_missing",
                    }
                )

    footers = list((await db.execute(select(SiteFooter))).scalars())
    for ftr in footers:
        for s_idx, sec in enumerate(ftr.sections or []):
            if not isinstance(sec, dict):
                continue
            for l_idx, item in enumerate(sec.get("links") or []):
                if not isinstance(item, dict):
                    continue
                label = str(item.get("label") or "").strip()
                href = str(item.get("href") or "").strip()
                is_prod, cur_slug = _extract_category_param(href)
                if not is_prod:
                    continue
                matched = match_category_for_menu_label(label, categories)
                if matched and (cur_slug or "").lower() != matched.slug.lower():
                    wrong_category_links.append(
                        {
                            "source": "site_footer",
                            "slug": ftr.slug,
                            "section": str(sec.get("title") or ""),
                            "section_index": s_idx,
                            "link_index": l_idx,
                            "label": label,
                            "current_href": href,
                            "suggested_href": f"/products?category={matched.slug}",
                            "matched_category": matched.name,
                        }
                    )
                elif cur_slug and cur_slug.lower() not in cat_by_slug:
                    wrong_category_links.append(
                        {
                            "source": "site_footer",
                            "slug": ftr.slug,
                            "section": str(sec.get("title") or ""),
                            "section_index": s_idx,
                            "link_index": l_idx,
                            "label": label,
                            "current_href": href,
                            "suggested_href": None,
                            "reason": "target_category_missing",
                        }
                    )

    # 2. Misspelled Home Appliances category
    misspelled_categories: list[dict[str, Any]] = []
    for cat in categories:
        if cat.slug.lower() == "home-applinces" or "applince" in (cat.name or "").lower():
            prod_count = int(
                (
                    await db.scalar(
                        select(func.count(Product.id)).where(Product.category_id == cat.id)
                    )
                )
                or 0
            )
            misspelled_categories.append(
                {
                    "id": str(cat.id),
                    "current_slug": cat.slug,
                    "current_label": cat.name,
                    "target_slug": "home-appliances",
                    "target_label": "Home Appliances",
                    "direct_product_count": prod_count,
                }
            )

    # 3. Brand mismatches on published products (read-only report)
    products = list(
        (await db.execute(select(Product).where(Product.published.is_(True)))).scalars()
    )
    brand_mismatches: list[dict[str, Any]] = []
    for prod in products:
        stored_brand = _extract_stored_brand(prod)
        prod_cat = cat_by_id.get(prod.category_id) if prod.category_id else None
        cat_label = (prod_cat.name if prod_cat else "").strip()
        title_brands = detect_title_brands(prod.title)

        reasons: list[str] = []
        if stored_brand and cat_label and stored_brand.lower() == cat_label.lower():
            reasons.append("brand_equals_category_name")
        if title_brands and stored_brand:
            if not any(tb.lower() in stored_brand.lower() for tb in title_brands):
                reasons.append("stored_brand_disagrees_with_title")
        elif title_brands and not stored_brand:
            reasons.append("brand_missing_in_specs")

        if reasons:
            brand_mismatches.append(
                {
                    "id": str(prod.id),
                    "slug": prod.slug,
                    "title": prod.title,
                    "category": cat_label,
                    "stored_brand": stored_brand,
                    "detected_title_brands": title_brands,
                    "reasons": reasons,
                }
            )

    return {
        "wrong_category_links": wrong_category_links,
        "misspelled_categories": misspelled_categories,
        "brand_mismatches": brand_mismatches,
        "summary": {
            "wrong_category_links_count": len(wrong_category_links),
            "misspelled_categories_count": len(misspelled_categories),
            "brand_mismatches_count": len(brand_mismatches),
        },
    }


async def fix_home_appliances_category_slug(
    db: AsyncSession, *, apply: bool = False
) -> dict[str, Any]:
    """Idempotent dry-run / opt-in fix for `home-applinces` -> `home-appliances`.

    Never deletes saved CMS menus — only updates link href targets referencing
    `category=home-applinces` to `category=home-appliances`.
    """
    old_cat = await db.scalar(select(Category).where(Category.slug == "home-applinces"))
    new_cat = await db.scalar(select(Category).where(Category.slug == "home-appliances"))

    actions: list[str] = []
    if old_cat is None and new_cat is not None:
        return {
            "mode": "apply" if apply else "dry_run",
            "status": "already_migrated",
            "actions": ["Category `home-appliances` already exists; nothing to rename."],
        }
    if old_cat is None:
        return {
            "mode": "apply" if apply else "dry_run",
            "status": "not_found",
            "actions": ["No `home-applinces` category found."],
        }
    if new_cat is not None:
        return {
            "mode": "apply" if apply else "dry_run",
            "status": "conflict_both_exist",
            "actions": [
                "Both `home-applinces` and `home-appliances` exist; manual review required."
            ],
        }

    actions.append(
        f"Rename category id={old_cat.id}: slug 'home-applinces' -> 'home-appliances', "
        f"label '{old_cat.name}' -> 'Home Appliances'."
    )
    if apply:
        old_cat.slug = "home-appliances"
        old_cat.name = "Home Appliances"

    # Update saved header/footer links referencing category=home-applinces without deleting menus
    for hdr in (await db.execute(select(SiteHeader))).scalars():
        items = copy.deepcopy(hdr.items or [])
        changed = False
        for item in items:
            if isinstance(item, dict) and "category=home-applinces" in str(item.get("href") or ""):
                new_href = str(item["href"]).replace(
                    "category=home-applinces", "category=home-appliances"
                )
                actions.append(
                    f"Update site_header '{hdr.slug}' link '{item.get('label')}': "
                    f"{item['href']} -> {new_href}"
                )
                item["href"] = new_href
                changed = True
        if changed and apply:
            hdr.items = items

    for ftr in (await db.execute(select(SiteFooter))).scalars():
        sections = copy.deepcopy(ftr.sections or [])
        changed = False
        for sec in sections:
            if not isinstance(sec, dict):
                continue
            for item in sec.get("links") or []:
                if isinstance(item, dict) and "category=home-applinces" in str(
                    item.get("href") or ""
                ):
                    new_href = str(item["href"]).replace(
                        "category=home-applinces", "category=home-appliances"
                    )
                    actions.append(
                        f"Update site_footer '{ftr.slug}' link '{item.get('label')}': "
                        f"{item['href']} -> {new_href}"
                    )
                    item["href"] = new_href
                    changed = True
        if changed and apply:
            ftr.sections = sections

    if apply:
        await db.commit()

    return {
        "mode": "apply" if apply else "dry_run",
        "status": "applied" if apply else "ready",
        "actions": actions,
    }
