"""Read-only dry-run SEO audit for Phase 10F.

Reports:
  1. Products with stale hard-coded prices in description / seo_description.
  2. Active blog posts missing related categories or products (with topic suggestions).
  3. Active categories with 0 published products.

NEVER modifies any database rows. Run with:
  uv run python scripts/audit_phase10f_seo.py
"""

from __future__ import annotations

import asyncio
import json

from app.db.session import AsyncSessionLocal
from app.services.category_seo_seed import audit_phase10f_seo_gaps


async def main() -> None:
    async with AsyncSessionLocal() as db:
        report = await audit_phase10f_seo_gaps(db)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
