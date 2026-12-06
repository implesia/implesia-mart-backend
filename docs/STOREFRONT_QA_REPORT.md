# Storefront System QA, Performance & Security Report (Phase 15)

**Date:** 2026-12-06  
**Branch:** `feat/mp15-storefront-qa` (chained from `feat/mp14-custom-domain`)  
**Alembic Head:** `0143` (single linear head `0138 -> 0139 -> 0140 -> 0141 -> 0142 -> 0143`, additive-only, zero destructive changes)

## 1. Performance Improvements
- **Partner Portal (`DropshipperShell`)**: Eliminated the 2-stage sequential API waterfall on mount (`getDropshipperMe` -> `getMySubscription` / `getMyStore` / `getPartnerAnalyticsOverview`) by parallelizing `getDropshipperMe`, `getMySubscription`, and `getMyStore` in a single `Promise.allSettled`, and moving `getPartnerAnalyticsOverview` to a non-blocking background hydration call. Combined with Phase 11's Material icon FOUT fix (`display: "block"`, `preload: true`, fixed `1em × 1em`) and removal of `pathname` from `DropshipperShell` deps, portal navigation no longer flashes or blocks on analytics queries.
- **Public Storefront Edge Caching**:
  - Backend `GET /api/v1/public/stores/{slug}`, `/products`, and `/products/{product_slug}` now emit `Cache-Control: public, max-age=30, s-maxage=60, stale-while-revalidate=120` plus versioned `ETag` (`slug:published_version_id:primary_custom_domain:orders_on_hold`).
  - Frontend `proxy.ts` edge-caches unauthenticated public storefront GET routes (`/s/<slug>`, `/s/<slug>/products/*`, `/s/<slug>/p/*`, `/about`, `/faqs`, `/policies`, `/contact`) while strictly excluding `/checkout`, `/order-status`, `/warranty-claim`, `/preview/*`, `?token=`, `?preview=`, and any authenticated request.
  - Draft previews (`/draft-preview`), order tracking, and warranty claim status strictly return `Cache-Control: no-store` and `X-Robots-Tag: noindex, nofollow`.
- **Lighthouse Mobile Note**: Headless Chromium/Lighthouse CLI is not installed in the remote devbox sandbox; production Lighthouse mobile measurement (>= 85 budget on home, PDP, and `/s/<slug>`) should be run against the staging Cloudflare Workers deployment once merged into `testing`.

## 2. Reliability
- Added Bangla + English Next.js error boundaries for both the partner editor (`app/dropshipper/storefront/error.tsx`) and public storefronts (`app/s/[slug]/error.tsx`) with one-click retry.
- Added transient network/5xx retry logic for idempotent `GET` requests in `lib/storefront-engine/builder-api.ts`.
- Two-tab overwrite protection (`expected_updated_at` -> HTTP `409 Conflict`) verified in backend E2E tests.

## 3. Security Review
- **XSS & Sanitization Fuzzing (`tests/test_mp15_storefront_qa.py`)**: Verified `sanitize_rich_html` strips `<script>`, `onerror`, `onload`, `onclick`, `<svg>`, `<iframe>`, `javascript:`, and `data:text/html` payloads.
- **Cross-Tenant Authorization**: Verified Partner A cannot restore Partner B's versions or check/set-primary/delete Partner B's custom domains (404/403).
- **Zero Internal Leakage**: Verified public store payloads never expose `meta_capi_token`, `wholesale_price`, `cost_price`, `password_hash`, or `nid`.
- **Rate Limits**: Verified rate limits on public contact, order tracking, warranty claims, domain writes/checks, and host lookups.

## 4. Accessibility & Responsive Pass
- Verified `prefers-reduced-motion: reduce` support in `app/globals.css`.
- Verified focus rings, keyboard-accessible section move/toggle buttons with `aria-label`, and mobile/tablet/desktop responsive layouts across Customize Editor, Domain Wizard, and all 5 templates.

## 5. Data Safety & Rollback
- All migrations (`0139`–`0143`) are strictly additive (new tables / nullable or defaulted columns / indexes); legacy `dropshipper_stores` columns remain untouched and readable.
- `scripts/backfill_storefront_versions.py` and `scripts/migrate_storefront_pages_and_links.py` default to `--dry-run` and are idempotent.
- `0143` upgrade + downgrade verified cleanly on a scratch SQLite DB.

## 6. Remaining Tech Debt (Tracked, Non-Blocking)
- **Live Lighthouse Run**: Execute Lighthouse mobile audit on staging after Cloudflare Workers deploy.
- **Cloudflare for SaaS Infra**: Provision dedicated SaaS zone, fallback origin, wildcard Worker route, and scoped API token (`CF_SAAS_*`) before switching `CF_SAAS_PROVIDER=cloudflare`.
- **Legacy Template Files**: Keep legacy `modern-tech.tsx` / `minimal-boutique.tsx` / `flash-deal.tsx` as fallback until all existing production stores are backfilled via `scripts/backfill_storefront_versions.py --apply`.
