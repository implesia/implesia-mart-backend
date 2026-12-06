"""Idempotent migration script for Phase 12: convert legacy plain-text pages & hash links.

Dry-run by default. Pass `--apply` to persist changes.
Never alters or deletes original legacy text; copies verbatim into rich_text sections.
"""

from __future__ import annotations

import argparse
import asyncio
import html
from typing import Any

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models.dropshipper_store import DropshipperStore
from app.models.storefront_engine import StorePage, StoreVersion

LEGACY_HASH_TO_PATH: dict[str, str] = {
    "#about": "/about",
    "#contact": "/contact",
    "#faq": "/faqs",
    "#faqs": "/faqs",
    "#returns": "/policies",
    "#return-policy": "/policies",
    "#privacy": "/policies",
    "#terms": "/policies",
}


def convert_legacy_hash_link(raw_href: str) -> dict[str, str] | None:
    cleaned = (raw_href or "").strip().lower()
    if cleaned in LEGACY_HASH_TO_PATH:
        return {"kind": "page_ref", "value": LEGACY_HASH_TO_PATH[cleaned], "label": ""}
    return None


def plain_text_to_verbatim_html(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    paragraphs = [f"<p>{html.escape(p.strip())}</p>" for p in text.splitlines() if p.strip()]
    return "".join(paragraphs)


async def run(*, apply: bool) -> dict[str, int]:
    stats = {"stores_scanned": 0, "pages_added": 0, "links_converted": 0}
    async with SessionLocal() as db:
        stores = (await db.scalars(select(DropshipperStore))).all()
        for store in stores:
            stats["stores_scanned"] += 1
            legacy_pages: dict[str, Any] = (
                store.pages_config if isinstance(store.pages_config, dict) else {}
            )
            versions = (
                await db.scalars(
                    select(StoreVersion).where(StoreVersion.store_id == store.id)
                )
            ).all()
            for ver in versions:
                # 1. Convert legacy hash links in menus_config
                menus = dict(ver.menus_config or {})
                changed_menu = False
                for menu_key in ("header", "footer"):
                    items = menus.get(menu_key)
                    if isinstance(items, list):
                        for item in items:
                            if isinstance(item, dict) and isinstance(item.get("href"), str):
                                converted = convert_legacy_hash_link(item["href"])
                                if converted:
                                    item["link"] = converted
                                    item["href"] = converted["value"]
                                    stats["links_converted"] += 1
                                    changed_menu = True
                if changed_menu and apply:
                    ver.menus_config = menus

                # 2. Ensure basic pages have verbatim legacy text if missing
                existing_keys = {
                    p.page_key
                    for p in (
                        await db.scalars(
                            select(StorePage).where(StorePage.version_id == ver.id)
                        )
                    ).all()
                }
                for key, path, title, ptype in (
                    ("about", "/about", "আমাদের সম্পর্কে", "about"),
                    ("contact", "/contact", "যোগাযোগ", "contact"),
                    ("faqs", "/faqs", "সাধারণ প্রশ্নোত্তর", "faq"),
                    ("policies", "/policies", "নীতিমালা", "policy"),
                ):
                    if key in existing_keys:
                        continue
                    raw_text = str(legacy_pages.get(key) or "")
                    body_html = plain_text_to_verbatim_html(raw_text)
                    stats["pages_added"] += 1
                    if apply:
                        db.add(
                            StorePage(
                                version_id=ver.id,
                                page_key=key,
                                page_type=ptype,
                                path=path,
                                title=title,
                                enabled=True,
                                sort_order=10,
                                seo_config={},
                                sections=(
                                    [
                                        {
                                            "id": f"{key}_body",
                                            "type": "rich_text",
                                            "variant": "default",
                                            "enabled": True,
                                            "settings": {
                                                "title": title,
                                                "body_html": body_html,
                                            },
                                            "blocks": [],
                                        }
                                    ]
                                    if body_html
                                    else []
                                ),
                            )
                        )
        if apply:
            await db.commit()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Commit changes (default: dry-run)")
    args = parser.parse_args()
    result = asyncio.run(run(apply=args.apply))
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"[{mode}] migrate_storefront_pages_and_links: {result}")


if __name__ == "__main__":
    main()
