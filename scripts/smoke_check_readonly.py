#!/usr/bin/env python3
"""Read-only smoke check script for Implesia Mart staging/production.

Strictly performs GET requests only — NEVER writes, mutates, or deletes data, and NEVER prints
secrets, tokens, or customer phone numbers.

Checks:
1. Admin & partner APIs return NO public `/media` NID URLs (private signed access only).
2. Published `/s/<slug>` (and store API) returns 200; unpublished/unknown slug returns 404.
3. Admin Orders filters (`status`, `date_from`/`date_to`, `search`) return HTTP 200.

Usage:
    uv run python scripts/smoke_check_readonly.py \
        --api-base https://implesia-mart-api-staging.example.com \
        --site-base https://implesia-mart-staging.implesiaitltd.workers.dev \
        --published-slug my-live-store \
        --unpublished-slug nonexistent-store-smoke-check-404

Auth tokens are read from environment variables (never passed on CLI args or logged):
    SMOKE_ADMIN_TOKEN   (optional; enables admin NID & Orders filter checks)
    SMOKE_PARTNER_TOKEN (optional; enables partner NID check)
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

NID_KEY_TOKENS = ("nid", "kyc")


def find_public_media_nid_urls(payload: Any, *, path: str = "$") -> list[str]:
    """Recursively scan a JSON payload for any NID/KYC field containing a public `/media` URL."""
    violations: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_lower = str(key).lower()
            child_path = f"{path}.{key}"
            if isinstance(value, str):
                val_lower = value.strip().lower()
                if any(tok in key_lower for tok in NID_KEY_TOKENS) and "/media/" in val_lower:
                    violations.append(f"{child_path} contains public /media URL")
            else:
                violations.extend(find_public_media_nid_urls(value, path=child_path))
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            violations.extend(find_public_media_nid_urls(item, path=f"{path}[{idx}]"))
    return violations


def run_checks(
    *,
    api_base: str,
    site_base: str | None,
    published_slug: str | None,
    unpublished_slug: str,
    admin_token: str | None,
    partner_token: str | None,
    timeout: float = 15.0,
) -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    api = api_base.rstrip("/")

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        if admin_token:
            hdrs = {"Authorization": f"Bearer {admin_token}"}
            r = client.get(
                f"{api}/api/v1/admin/dropshipping/partners",
                params={"page": "1", "page_size": "20"},
                headers=hdrs,
            )
            if r.status_code != 200:
                results.append(("admin_nid_no_public_media", False, f"HTTP {r.status_code}"))
            else:
                bad = find_public_media_nid_urls(r.json())
                if bad:
                    results.append(("admin_nid_no_public_media", False, "; ".join(bad[:5])))
                else:
                    results.append(("admin_nid_no_public_media", True, "No public /media NID URLs"))

            today = datetime.now(UTC).date()
            week_ago = today - timedelta(days=7)
            filter_cases = [
                ("status", {"status": "pending", "page": "1", "page_size": "5"}),
                (
                    "date_range",
                    {
                        "date_from": week_ago.isoformat(),
                        "date_to": today.isoformat(),
                        "page": "1",
                        "page_size": "5",
                    },
                ),
                ("search", {"search": "IMP-", "page": "1", "page_size": "5"}),
            ]
            all_ok = True
            details: list[str] = []
            for label, params in filter_cases:
                ro = client.get(f"{api}/api/v1/admin/orders", params=params, headers=hdrs)
                if ro.status_code != 200 or "items" not in ro.json():
                    all_ok = False
                    details.append(f"{label}=HTTP {ro.status_code}")
                else:
                    details.append(f"{label}=OK({len(ro.json().get('items', []))})")
            results.append(("admin_orders_filters", all_ok, ", ".join(details)))
        else:
            results.append(("admin_checks", True, "SKIPPED (SMOKE_ADMIN_TOKEN not set)"))

        if partner_token:
            hdrs = {"Authorization": f"Bearer {partner_token}"}
            rp = client.get(f"{api}/api/v1/dropshipper/me", headers=hdrs)
            if rp.status_code != 200:
                results.append(("partner_nid_no_public_media", False, f"HTTP {rp.status_code}"))
            else:
                bad = find_public_media_nid_urls(rp.json())
                if bad:
                    results.append(("partner_nid_no_public_media", False, "; ".join(bad[:5])))
                else:
                    results.append(
                        ("partner_nid_no_public_media", True, "No public /media NID URLs")
                    )
        else:
            results.append(("partner_checks", True, "SKIPPED (SMOKE_PARTNER_TOKEN not set)"))

        if published_slug:
            r_pub = client.get(f"{api}/api/v1/public/stores/{published_slug}")
            results.append(
                (
                    "published_store_api",
                    r_pub.status_code == 200,
                    f"/api/v1/public/stores/{published_slug} -> HTTP {r_pub.status_code}",
                )
            )
            if site_base:
                r_site = client.get(f"{site_base.rstrip('/')}/s/{published_slug}")
                results.append(
                    (
                        "published_store_page",
                        r_site.status_code == 200,
                        f"/s/{published_slug} -> HTTP {r_site.status_code}",
                    )
                )
        else:
            results.append(("published_store", True, "SKIPPED (--published-slug not provided)"))

        r_unpub = client.get(f"{api}/api/v1/public/stores/{unpublished_slug}")
        results.append(
            (
                "unpublished_store_api_404",
                r_unpub.status_code == 404,
                f"/api/v1/public/stores/{unpublished_slug} -> HTTP {r_unpub.status_code}",
            )
        )
        if site_base:
            r_site_404 = client.get(f"{site_base.rstrip('/')}/s/{unpublished_slug}")
            results.append(
                (
                    "unpublished_store_page_404",
                    r_site_404.status_code == 404,
                    f"/s/{unpublished_slug} -> HTTP {r_site_404.status_code}",
                )
            )

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only smoke checks for Implesia Mart.")
    parser.add_argument("--api-base", required=True, help="Backend API base URL")
    parser.add_argument("--site-base", default=None, help="Optional frontend base URL")
    parser.add_argument("--published-slug", default=None, help="Published store slug (200)")
    parser.add_argument(
        "--unpublished-slug",
        default="nonexistent-smoke-check-store-404",
        help="Unpublished or unknown store slug (404)",
    )
    args = parser.parse_args()

    results = run_checks(
        api_base=args.api_base,
        site_base=args.site_base,
        published_slug=args.published_slug,
        unpublished_slug=args.unpublished_slug,
        admin_token=os.environ.get("SMOKE_ADMIN_TOKEN") or None,
        partner_token=os.environ.get("SMOKE_PARTNER_TOKEN") or None,
    )

    failed = 0
    for name, ok, detail in results:
        status = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"[{status}] {name}: {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
