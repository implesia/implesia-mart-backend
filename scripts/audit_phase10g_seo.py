"""Read-only Phase 10G technical SEO audit CLI.

Usage:
    uv run python scripts/audit_phase10g_seo.py

Reports without mutating any DB rows:
  1. Wrong category links in saved site_header / site_footer menus
  2. Misspelled `home-applinces` category
  3. Product brand mismatches (e.g. RFL KookS showing Vision, Tynor showing category name)
"""

from __future__ import annotations

import asyncio
import json

from app.db.session import AsyncSessionLocal
from app.services.seo_technical_audit import audit_phase10g_seo


async def _main() -> None:
    async with AsyncSessionLocal() as db:
        report = await audit_phase10g_seo(db)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(_main())
