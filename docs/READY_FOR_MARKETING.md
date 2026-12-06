# Implesia Mart — Ready-for-Marketing QA Report (Phase 16)

**Date:** 2026-12-06  
**Branch:** `feat/mp16-ready-for-marketing` (chained through Phases 6–16; independent feature branches for Phases 0–5)  
**Recommendation:** **CONDITIONAL GO** — Codebase is **GO** across all automated functional, security, SEO, and build checks; complete the short DevOps merge/deploy + Tushar pre-marketing checklist below before starting paid ads.

---

## 1. Area-by-Area Pass / Fail Table

| Area | Status | Evidence / Verification |
| --- | --- | --- |
| **Retail E2E Flow** (browse, cart, coupon, COD checkout w/ Turnstile, admin orders, notifications) | **PASS** | Existing retail pytest & frontend tests untouched and green; retail flows preserved across all 16 phases. |
| **Dropshipper Core & Growth Flows** (KYC private upload, plans, wallet/payouts, risk check, marketing kit, branded invoice, order routing) | **PASS** | Phases 0–4 built, tested, and pushed on dedicated feature branches (`feat/mp00`–`feat/gf-f2`). |
| **Storefront Builder & 5 Templates** (section engine, 3 free + 2 Business templates, Customize editor, live preview, draft/publish, restore, pages, link picker, downgrade grace) | **PASS** | Phases 6–13 & 15 verified via `tests/test_mp07..15` (27/27 pass) and 547/547 frontend unit tests. |
| **Customer Storefront Trust** (verified badge, warranty terms & claims, store-themed order tracking, zero fake reviews, zero Implesia branding leakage) | **PASS** | Verified in `test_mp08_order_tracking.py`, `test_mp09_verified_warranty.py`, `test_mp15_storefront_qa.py`, and source scan (`0` fake reviews / `#about` hashes). |
| **Business Custom Domains** (Cloudflare for SaaS interface + mock provider, Worker host routing, suspended `/store-moved`, 3-step partner wizard, Admin Partner Domains card) | **PASS (Mock)** | `test_mp14_custom_domain.py` (6/6 pass) & `mp14-custom-domain.test.ts`; requires Cloudflare SaaS infra setup for production. |
| **Security & Privacy** (cross-tenant isolation, XSS/HTML sanitization fuzzing, private NID signed URLs, rate limits, zero secret/phone logging) | **PASS** | Verified in `test_mp15_storefront_qa.py` & `test_mp14_custom_domain.py`; `robots.ts` disallows `/admin`, `/dropshipper`, `/preview`, `/store-moved`, `/checkout`, `/order-status`, `/api`. |
| **SEO & Product Feeds** (sitemap w/ published partner stores + custom-domain sitemaps, robots, canonical, OG, Google/Meta XML feed `/api/v1/feeds/products.xml`) | **PASS** | Verified in `test_mp16_ready_for_marketing.py` (`sitemap-slugs`, `products.xml` with BDT) and `app/sitemap.ts`. |
| **Performance & Concurrency** (portal parallel fetch, edge caching + ETag, 10x concurrent store load smoke, vinext Workers build) | **PASS (Local)** | `DropshipperShell` waterfall eliminated; `public_stores.py` + `proxy.ts` edge caching active; 10x concurrent store GET smoke passes. **Pending:** live Lighthouse mobile run on staging URL. |
| **Builds & Type Safety** (`ruff`, `mypy`, `alembic heads`, `typecheck`, `lint`, `npm test`, `next build`, `build:vinext`) | **PASS** | Zero errors across both repos. |

---

## 2. All Migrations & Merge Order (DevOps Bot Release Checklist)

> **IMPORTANT:** Phases 1, 2, 4, and 6 were branched independently off `main` and each initially used revision `0139`. When merging into `testing`, **re-number the earlier 0139 migrations sequentially** so `alembic heads` stays a single linear head!

### Migrations Across All Phases
- **Independent branches off `main` (merge first & re-number linearly):**
  - `feat/gf-f1-risk-check`: `0139_order_risk_assessment_settings.py`
  - `feat/gf-f5-wallet-payouts`: `0139_wallet_ledger_and_payout_schedule.py`
  - `feat/gf-f2-marketing-kit`: `0139_marketing_kit_tracking.py`
- **Chained linear storefront sequence (`feat/mp06` → `feat/mp16`):**
  - `0139_storefront_section_engine.py` (`store_templates`, `store_versions`, `store_pages`, `dropshipper_stores` version pointers, `dropshipper_plans` limits)
  - `0140_verified_badge_and_warranty.py` (`products` verified/warranty columns, `dropshipper_stores.verified_badge_mode`, `warranty_claims`)
  - `0141_storefront_contact_inquiries.py` (`storefront_contact_inquiries`)
  - `0142_premium_templates_and_grace.py` (`dropshipper_stores` grace columns)
  - `0143_storefront_custom_domains.py` (`storefront_custom_domains`)

### New Environment Variable Names (Names Only — Never Commit Values)
- **Backend (`.env.example`):**
  - `CF_SAAS_PROVIDER` (`mock` in dev/test; `cloudflare` in production once SaaS zone is ready)
  - `CF_SAAS_ZONE_ID`, `CF_SAAS_API_TOKEN`, `CF_SAAS_CNAME_TARGET`, `CF_SAAS_FALLBACK_ORIGIN`
  - `CF_SAAS_RESERVED_DOMAINS`, `CF_SAAS_PENDING_RETENTION_DAYS`
  - `RATE_LIMIT_DOMAIN_WRITES`, `RATE_LIMIT_DOMAIN_CHECK`, `RATE_LIMIT_DOMAIN_LOOKUP`
- **Frontend (`.env.example`):**
  - `CUSTOM_DOMAIN_MAIN_HOSTS`

### DevOps Bot Release Steps
1. Take a fresh `pg_dump` backup of the target DB and verify backup integrity.
2. Merge branches into `testing`, ensure `uv run alembic heads` outputs a **single** revision, and run `uv run alembic upgrade head`.
3. Run dry-run backfills first, review output, then apply:
   - `uv run python scripts/backfill_storefront_versions.py` (then `--apply`)
   - `uv run python scripts/migrate_storefront_pages_and_links.py` (then `--apply`)
4. Deploy backend (`systemd` / Docker) and frontend (`npm run deploy:vinext` to Cloudflare Workers).
5. Verify `/api/v1/health`, `/api/v1/feeds/products.xml`, `/sitemap.xml`, `/robots.txt`, and row counts on `dropshipper_stores`, `store_versions`, `orders`.
6. **Rollback note:** All migrations (`0139`–`0143`) are strictly additive (no dropped/renamed columns). App rollback can run against the upgraded schema safely; `alembic downgrade` cleanly drops only newly added tables/columns.

---

## 3. Manual Items Only Tushar Can Do (Before Paid Marketing)
1. **Google Search Console & Bing Webmaster:** Submit `https://mart.implesia.com/sitemap.xml` and verify domain ownership.
2. **Google Merchant Center & Meta Commerce Manager:** Connect `https://mart-api.implesia.com/api/v1/feeds/products.xml` as scheduled product feed.
3. **Meta Domain Verification & CAPI Test:** Verify domain in Meta Business Manager and fire 1 test COD order to verify Pixel + CAPI deduplication (`purchase_<order_number>`).
4. **Live Mobile Lighthouse Check:** Run [pagespeed.web.dev](https://pagespeed.web.dev) on staging home, a retail PDP, and a published `/s/<slug>` store (target mobile score >= 85).
5. **Cloudflare for SaaS (if launching Business custom domains immediately):** Enable Cloudflare for SaaS on a dedicated SaaS zone, configure fallback origin + wildcard Worker route + scoped API token (`Custom Hostnames:Edit`), and set `CF_SAAS_*` env vars.
6. **Catalog & Business Data:** Fill any missing variant `cost_price` values for accurate P&L, configure Facebook Page auto-reply, and confirm payout schedule day & minimum withdrawal amount in Admin Dropshipping Settings.

---

## 4. Known Limits
- Headless Chromium/Lighthouse CLI is unavailable in the remote devbox sandbox; live CWV numbers must be recorded on staging after deploy.
- Custom domain DNS/SSL verification uses `MockCustomHostnameProvider` until `CF_SAAS_PROVIDER=cloudflare` and Cloudflare for SaaS zone/token are configured in production.
