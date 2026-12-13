"""Dry-run-by-default diagnostic script for UX-02: duplicate catalog descriptions & slug mismatches.

Usage (read-only dry run):
    uv run python -m scripts.check_catalog_descriptions_and_slugs

Opt-in slug repair (never modifies descriptions automatically; never deletes rows):
    uv run python -m scripts.check_catalog_descriptions_and_slugs --apply
"""

from __future__ import annotations

import argparse
import asyncio
import re
from collections import defaultdict

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.product import Product

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _slugify(title: str) -> str:
    tokens = _TOKEN_RE.findall(title.lower())
    return "-".join(tokens)[:100] or "product"


def _slug_matches_title(slug: str, title: str) -> bool:
    title_tokens = {t for t in _TOKEN_RE.findall(title.lower()) if len(t) >= 3}
    slug_tokens = {t for t in _TOKEN_RE.findall(slug.lower()) if len(t) >= 3}
    if not title_tokens:
        return True
    return bool(title_tokens & slug_tokens)


async def run(*, apply: bool = False) -> None:
    async with AsyncSessionLocal() as db:
        products = list(
            (
                await db.scalars(
                    select(Product)
                    .where(Product.allow_dropshipping.is_(True))
                    .order_by(Product.created_at.asc())
                )
            ).all()
        )
        by_desc: dict[str, list[Product]] = defaultdict(list)
        mismatched_slugs: list[Product] = []
        existing_slugs = {p.slug for p in products}

        for p in products:
            content = p.content if isinstance(p.content, dict) else {}
            desc = str(content.get("description") or "").strip()
            if desc:
                by_desc[desc].append(p)
            if not _slug_matches_title(p.slug, p.title):
                mismatched_slugs.append(p)

        dup_desc_groups = {d: items for d, items in by_desc.items() if len(items) > 1}
        print(f"Total dropshippable products: {len(products)}")
        print(f"Duplicate description groups: {len(dup_desc_groups)}")
        for idx, (desc, items) in enumerate(dup_desc_groups.items(), start=1):
            slugs = ", ".join(p.slug for p in items[:10])
            print(
                f"  Group {idx}: {len(items)} products share description ({desc[:60]!r}): {slugs}"
            )

        print(f"Mismatched slug-vs-title products: {len(mismatched_slugs)}")
        updated = 0
        for p in mismatched_slugs:
            candidate = _slugify(p.title)
            base = candidate
            suffix = 2
            while candidate in existing_slugs and candidate != p.slug:
                candidate = f"{base}-{suffix}"
                suffix += 1
            print(f"  {p.id}: {p.slug!r} -> {candidate!r} (title={p.title!r})")
            if apply and candidate != p.slug:
                existing_slugs.discard(p.slug)
                p.slug = candidate
                existing_slugs.add(candidate)
                updated += 1

        if apply and updated > 0:
            await db.commit()
            print(f"Applied {updated} slug updates.")
        elif apply:
            print("No slug updates needed.")
        else:
            print("Dry run complete (pass --apply to update mismatched slugs).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Check catalog descriptions and slugs (UX-02).")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Update mismatched slugs in-place (opt-in; default is dry-run).",
    )
    args = parser.parse_args()
    asyncio.run(run(apply=args.apply))


if __name__ == "__main__":
    main()
