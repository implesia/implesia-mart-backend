"""Idempotent migration script for Phase 12: convert legacy plain-text pages & hash links.

Dry-run by default. Pass `--apply` to persist changes.
Never alters or deletes original legacy text; copies verbatim into rich_text sections.

Each store is one transaction. A failure rolls back that store's partial writes and
leaves stores already committed untouched. Dry-run validates page types against
``StorePageType`` (the same set as ``ck_store_pages_store_pages_type_valid``)
before counting a page, so a disallowed type fails the dry-run.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import html
import sys
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import SessionLocal
from app.models.dropshipper_store import DropshipperStore
from app.models.storefront_engine import StorePage, StorePageType, StoreVersion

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

# FAQ content is a custom page. ``faq`` is not a StorePageType and is rejected
# by the store_pages page_type check constraint.
DEFAULT_PAGES: tuple[tuple[str, str, str, str], ...] = (
    ("about", "/about", "আমাদের সম্পর্কে", StorePageType.ABOUT.value),
    ("contact", "/contact", "যোগাযোগ", StorePageType.CONTACT.value),
    ("faqs", "/faqs", "সাধারণ প্রশ্নোত্তর", StorePageType.CUSTOM.value),
    ("policies", "/policies", "নীতিমালা", StorePageType.POLICY.value),
)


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


def validate_page_type(ptype: str) -> None:
    """Reject a page type the store_pages check constraint would reject."""
    valid_types = {member.value for member in StorePageType}
    if ptype not in valid_types:
        allowed = ", ".join(sorted(valid_types))
        raise ValueError(
            f"Invalid page_type '{ptype}'. Must be one of: {allowed}. "
            "Constraint ck_store_pages_store_pages_type_valid would reject this row."
        )


async def run(*, apply: bool, db: AsyncSession | None = None) -> dict[str, int]:
    """Run the migration. Pass ``db`` from tests; otherwise open a session."""
    stats = {"stores_scanned": 0, "pages_added": 0, "links_converted": 0, "stores_failed": 0}

    if db is not None:
        return await _run_with_session(db, apply=apply, stats=stats)

    async with SessionLocal() as session:
        return await _run_with_session(session, apply=apply, stats=stats)


async def _run_with_session(
    db: AsyncSession, *, apply: bool, stats: dict[str, int]
) -> dict[str, int]:
    store_ids = list((await db.scalars(select(DropshipperStore.id))).all())

    for store_id in store_ids:
        stats["stores_scanned"] += 1
        try:
            async with db.begin_nested():
                await _migrate_store(db, store_id, apply=apply, stats=stats)
            if apply:
                await db.commit()
        except Exception as exc:
            stats["stores_failed"] += 1
            print(f"ERROR processing store {store_id}: {exc}", file=sys.stderr)
            await db.rollback()
            continue

    return stats


async def _migrate_store(
    db: AsyncSession,
    store_id: Any,
    *,
    apply: bool,
    stats: dict[str, int],
) -> None:
    store = await db.get(DropshipperStore, store_id)
    if store is None:
        return

    # Validate before any write or counter so dry-run fails on a bad page type
    # and a later page cannot leave this store half-counted.
    for _key, _path, _title, ptype in DEFAULT_PAGES:
        validate_page_type(ptype)

    legacy_pages: dict[str, Any] = (
        store.pages_config if isinstance(store.pages_config, dict) else {}
    )
    versions = (
        await db.scalars(select(StoreVersion).where(StoreVersion.store_id == store.id))
    ).all()

    for ver in versions:
        menus = copy.deepcopy(ver.menus_config or {})
        changed_menu = False
        for menu_key in ("header", "footer"):
            items = menus.get(menu_key)
            if not isinstance(items, list):
                continue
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

        existing_keys = {
            page.page_key
            for page in (
                await db.scalars(select(StorePage).where(StorePage.version_id == ver.id))
            ).all()
        }
        for key, path, title, ptype in DEFAULT_PAGES:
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
        await db.flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Commit changes (default: dry-run)")
    args = parser.parse_args()
    result = asyncio.run(run(apply=args.apply))
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"[{mode}] migrate_storefront_pages_and_links: {result}")
    if result["stores_failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
