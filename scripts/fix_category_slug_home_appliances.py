"""Idempotent dry-run script to fix misspelled `home-applinces` -> `home-appliances`.

Default mode is DRY-RUN (no DB writes). Take a DB backup before running with `--apply`.

Usage:
    uv run python scripts/fix_category_slug_home_appliances.py          # dry-run
    uv run python scripts/fix_category_slug_home_appliances.py --apply  # apply after approval
"""

from __future__ import annotations

import argparse
import asyncio
import json

from app.db.session import AsyncSessionLocal
from app.services.seo_technical_audit import fix_home_appliances_category_slug


async def _main(apply: bool) -> None:
    async with AsyncSessionLocal() as db:
        result = await fix_home_appliances_category_slug(db, apply=apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fix home-applinces -> home-appliances slug")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the rename and menu link updates (default is dry-run).",
    )
    args = parser.parse_args()
    asyncio.run(_main(apply=args.apply))
