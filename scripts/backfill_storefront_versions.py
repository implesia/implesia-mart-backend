"""Idempotent backfill: create Version 1 in store_versions/store_pages for legacy stores.

Dry-run by default. Pass `--apply` to commit changes.
Legacy columns on dropshipper_stores are NEVER modified or dropped.

Usage:
    uv run python scripts/backfill_storefront_versions.py            # dry-run
    uv run python scripts/backfill_storefront_versions.py --apply    # apply
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db.session import SessionLocal  # noqa: E402
from app.models.dropshipper_store import DropshipperStore  # noqa: E402
from app.models.storefront_engine import StoreVersion  # noqa: E402
from app.services.storefront_engine_service import (  # noqa: E402
    ensure_store_has_version,
    map_legacy_store_to_v1_spec,
)


async def backfill_storefront_versions(
    db: AsyncSession,
    *,
    apply: bool = False,
) -> dict[str, object]:
    stores = (await db.scalars(select(DropshipperStore))).all()
    existing_store_ids = set((await db.scalars(select(StoreVersion.store_id).distinct())).all())

    total = len(stores)
    skipped_existing = 0
    to_create = 0
    created = 0
    failed_store_ids: list[str] = []

    for store in stores:
        if store.id in existing_store_ids:
            skipped_existing += 1
            continue
        try:
            # Validate deterministic 1:1 mapping in both dry-run and apply modes
            map_legacy_store_to_v1_spec(store)
            to_create += 1
            if apply:
                await ensure_store_has_version(db, store)
                created += 1
        except Exception:  # noqa: BLE001
            failed_store_ids.append(str(store.id))

    if apply:
        await db.commit()
    else:
        await db.rollback()

    return {
        "mode": "apply" if apply else "dry_run",
        "total_stores": total,
        "skipped_existing": skipped_existing,
        "to_create": to_create,
        "created": created,
        "failed_store_ids": failed_store_ids,
    }


async def _main(apply: bool) -> int:
    async with SessionLocal() as db:
        report = await backfill_storefront_versions(db, apply=apply)
    print(f"Storefront Version 1 Backfill ({report['mode']}):")
    print(f"  total_stores     : {report['total_stores']}")
    print(f"  skipped_existing : {report['skipped_existing']}")
    print(f"  to_create        : {report['to_create']}")
    print(f"  created          : {report['created']}")
    print(f"  failed_stores    : {report['failed_store_ids']}")
    return 1 if report["failed_store_ids"] else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Backfill Version 1 for legacy dropshipper stores."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Commit changes to the database (default is dry-run).",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main(apply=args.apply)))
