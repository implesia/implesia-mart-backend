# TODO

> **Status update (2026-11-24):** Some items below are still marked "not live" or "pending production deployment". Check the frontend repo `docs/ops/RELEASE_LOG.md` before treating them as undeployed. The 24 Nov 2026 release applied migrations `0108` and `0109` on production (`main` `87b65c2`).

Open items found in the code and in recent work. Remove an item when it is done.

## Not applied — soft NID check migration `0153` (2026-12-13)

- Additive migration `0153_dropshipper_nid_check.py` (`down_revision = "0152"`) adds nullable `dropshipper_profiles.nid_check_status` and `nid_check_details`. Do not run it on testing, staging, or production until the owner approves it against a verified backup. No backfill. Existing applications stay null until they apply again.

## Done (Pending Production Deployment — Phases 23–24 / Migration `0112`)

- **Phase 23 — Hardened Steadfast Merchant API Client & Courier Operations (2026-11-25):**
  - **Alembic Migration `0112_steadfast_courier_integration.py` (single head `0112`, `down_revision="0111"`):** Additive tables `courier_shipments` (partial unique index on non-null `consignment_id`), `courier_webhook_events` (`event_key` unique idempotency), and `courier_locations` (`(provider, district, police_station)` unique), plus widened `order_activities.action` CHECK (`courier_booked`, `courier_webhook`, `return_requested`).
  - Hardened async `SteadfastClient` (`app/services/courier/steadfast_client.py`) with `{};<>$` sanitizer & field truncation, Redis-backed 3-strike 10-minute `401` circuit breaker (never retries 401), 60s Redis caches, per-item HTTP 200 bulk error inspection, and upgraded `SteadfastProvider` (`/fraud_check/score/{phone}` with 404 fallback).
  - Mounted `/api/v1/admin/courier/steadfast/*` (`ping`, `book`, `bulk-book`, `refresh-status`, `tracking`, `pickup-request`, `return-requests`, `overview`, `sync-locations`) + public cached `GET /api/v1/delivery/locations`.
- **Phase 24 — Steadfast Webhook Automation, Superadmin COD Reconciliation & Customer Live Tracking (2026-11-25):**
  - Mounted `POST /api/v1/webhooks/steadfast` (`STEADFAST_WEBHOOK_SECRET` constant-time auth, fail closed if empty, idempotent `courier_webhook_events`).
  - Strict accounting rules: never finalizes orders/accounting on `*_approval_pending`; auto-transitions confirmed `delivered` orders with customer notifications + WS + Web Push; flags `partial_delivered` without overwriting totals; sets `is_return_received=True` ONLY on `cancelled_return_received` or `partial_delivered_return_received`; alerts + optional Telegram on `hold`/`exceptional`.
  - Superadmin-only (`RequireSuperadmin`) finance & idempotent COD reconciliation endpoints (`/balance`, `/payments`, `/payments/{id}`, `/payments/{id}/reconcile`).
  - Wired sanitized customer-friendly `live_events` & `tracking_url` into `GET /api/v1/customer/orders/{number}/tracking` and `POST /api/v1/orders/lookup`.

## Live in Production (Deployed Migrations `0093`–`0111`)

- Inventory ledger & opening stock (`0093`), sales reports (`0094`), coupons (`0096`), orders desk (`0097`), order print/tracking (`0098`), storefront SEO (`0099`), customer auth/notifications/reviews (`0102`–`0104`), SaaS accounting & superadmin safe deletion (`0105`), dynamic RBAC (`0106`–`0108`), customer phone report & courier check cache (`0109`), real-time WebSocket + Redis Pub/Sub & Direct Communication Engine (`0110`), Web Push notifications (`0111`), Meta CAPI match quality, and Turnstile checkout verification.

## Done (not live) — Phase 3B scheduler, expiry reminders, order hold & nightly summary (2026-12-02)

- Additive migration `0129_scheduler_expiry_hold.py` (`down_revision = "0128"`, single head `0129`) adds `scheduled_job_configs`, `scheduled_job_runs`, `dropshipper_account_events`, expiry/hold columns on `dropshipper_subscriptions`, policy/timeout columns on `dropshipping_settings`, and `orders.partner_reminded_24h_at`.
- In-process `BackgroundScheduler` with Redis distributed locks, unified bilingual expiry reminders (hourly + lazy `resolve_effective_plan`), configurable `downgrade_to_free` / `hold_new_orders` policy, 24h awaiting-partner reminder + 48h auto-cancel, nightly 21:00 Asia/Dhaka Telegram summary, and `/api/v1/admin/scheduler/jobs` API. Ship with frontend `feat/p3b-scheduler-expiry`.
## Done (not live) — Phase 4A subscription history, dynamic plans & launch free mode (2026-12-02)

- Additive migration `0130_plans_history_launch_mode.py` (`down_revision = "0129"`, single head `0130`) adds `dropshipper_subscription_periods`, `dropshipper_account_events`, plan config columns (`name_bn`, `description_bn`, `max_templates`, `allow_ad_profit_analytics`, `allow_priority_support`, `is_public`, `highlight_badge`, `monthly_price_tbd`, `yearly_price_tbd`), and settings (`subscription_grace_days`, `launch_free_mode`, `launch_notice_days`, `launch_free_ends_at`).
- After running `alembic upgrade head` (with a fresh backup), run `uv run python scripts/backfill_dropship_history.py` (`--dry-run` first, then `--apply`) to populate historical periods and account events. Ship with frontend `feat/p4a-plans-history`.
## Done (not live) — Admin Dropshipper Management Console (2026-12-02)

- Additive migration `0131_admin_dropshipper_console.py` (`down_revision = "0130"`, single head `0131`) adds `dropshipper_admin_notes`, `dropshipper_subscription_periods`, `dropshipper_account_events`, and `dropshipper_subscriptions.order_hold_active`.
- Added `/api/v1/admin/dropshipping/console/*` (overview KPIs, subscriptions analytics & expiring directory, tabbed partner orders/subscription/wallet/events/notes/grant-plan, performance & inventory-demand reports, and `.xlsx` exports). Ship with frontend `feat/admin-dropshipper-console`.
## Done (not live) — Dropship Inventory Reports & Catalog Excel Import (2026-12-02)

- Additive migration `0132_dropship_inventory_reports.py` (`down_revision = "0131"`, single head `0132`) adds low-stock notification/lead-day settings and `dropship_catalog_import_batches`.
- Added `/api/v1/admin/dropshipping/inventory/*` (demand vs stock, per-partner products, held awaiting-partner orders, `.xlsx` exports, validated catalog import + one-click undo) and strict out-of-stock storefront guard. Ship with frontend `feat/dropship-inventory-reports`.
## Done (not live) — Phase 4B Dropshipper Portal UX (2026-12-02)

- Additive migration `0133_p4b_portal_ux.py` (`down_revision = "0132"`, single head `0133`) adds onboarding checklist fields, help video URL setting, and payout account change requests.
- Added `/api/v1/dropshipper/onboarding*`, `/catalog/bulk-add`, `/orders/bulk-confirm`, `/billing/history`, and `/wallet/payout-account-change`. Ship with frontend `feat/p4b-portal-ux`.
## Done (not live) — Phase 5A public dropshipping landing & safe catalog preview (`feat/p5a-landing`, 2026-12-02)

- Additive migration `0134_p5a_landing.py` (`down_revision = "0133"`, single head `0134`) adds landing settings (`approval_review_time_bn/en`, `launch_mode_enabled`, `launch_mode_note_bn/en`, `calc_example_*`) on `dropshipping_settings` and `is_price_tbd` on `dropshipper_plans`.
- Added rate-limited, cached `GET /api/v1/public/dropshipping/catalog-preview` (safe fields only, never cost/wholesale) and extended `GET /api/v1/public/dropshipping/settings` with live counts & policy text. Ship with frontend `feat/p5a-landing`.
## Done (not live) — Phase 5B home dual strip toggle & review time (`feat/p5b-nav-signup`, 2026-12-02)

- Additive migration `0135_p5b_nav_signup.py` (`down_revision = "0134"`, single head `0135`) adds `show_home_dual_strip`, `approval_review_time_bn`, and `approval_review_time_en` on `dropshipping_settings`. Ship with frontend `feat/p5b-nav-signup`.
## Done (not live) — Phase 6A admin dropshipping automation (`feat/p6a-admin-automation`, 2026-12-02)

- Additive migration `0136_p6a_admin_automation.py` (`down_revision = "0135"`, single head `0136`) adds `dropship_catalog_change_batches` and eligibility/risk settings on `dropshipping_settings`.
- Added bulk pricing preview/apply/undo, bulk enable/disable, payout `.xlsx` export + bulk mark-paid (manual & `.xlsx` preview), partner cancel rate + advisory eligibility indicator, configurable auto-suspend (default OFF), and `call_to_confirm_flag` on the order desk. Ship with frontend `feat/p6a-admin-automation`.
## Done (not live) — testing readiness (2026-12-03)

- Additive migration `0138_fk_indexes_and_starter_templates.py` (`down_revision = "0137"`, single head `0138`) adds eight foreign-key indexes and sets Starter `max_templates` from `NULL` to `1`. Paid plans stay unlimited. Public settings omit `rto_fixed_fee`. Pricing-rule preview requires `dropshipping:write`.
## Done (not live) — Phase 6B customer self-service, product XML feed & consolidated docs (2026-12-02)

- Additive migration `0137_p6b_customer_feed.py` (`down_revision = "0136"`, single head `0137`) adds `customer_return_requests`.
- Customer self-cancel (`status == "new"` via canonical `order_service.update_order`), return/replacement requests within `RETURN_WINDOW_DAYS` (default 3) with private photo storage + Telegram alert + admin queue (no automatic refund), "আবার কিনুন" reorder at live prices, and public cached XML product feed (`GET /api/v1/feeds/products.xml`). Ship with frontend `feat/p6b-customer-feed`.

## Done (not live) — Phase 2 email service, password reset & email verification (2026-12-02)

- Additive migration `0127_email_auth_tokens.py` (`down_revision = "0126"`, single head `0127`) adds `users.email_verified_at` and `user_auth_tokens`.
- Reusable async SMTP email service (`app/services/email_service.py`) with bilingual `bn`/`en` template registry, forgot/reset password with Turnstile + rate limits + full session revocation, email verification, and required email for dropshipper applications. Note Gmail SMTP ~500/day limit. Ship with frontend `feat/p2-email-password-reset`.
## Done (not live) — Phase 3A dropshipping notifications, badges & preferences (2026-12-02)

- Additive migration `0128_dropship_notification_prefs.py` (`down_revision = "0126"`; renumber to `0128` if P2 merges first) adds `notification_preferences`, `payout_account_change_pending`, and `rto_alert_last_sent_at` on `dropshipper_profiles`.
- Wired all admin dropshipping alerts (Telegram via `TELEGRAM_DROPSHIP_CHAT_IDS` fallback, `dropshipping:read` Web Push, `rt:staff:dropshipping`), sidebar queue badge counts (`GET /api/v1/admin/dropshipping/badges`), partner lifecycle/money/security notifications, and partner notification preferences (`GET`/`PATCH /api/v1/dropshipper/notification-preferences`). Ship with frontend `feat/p3a-notifications`.

## Done (not live) — Dropship order routing & single alert (2026-12-01)

- Additive migration `0126_dropship_order_routing.py` (`down_revision = "0125"`) adds auto-forward lock columns on `dropshipper_profiles` and `implesia_alerted_at`/`forwarded_source` on `orders`.
- Storefront orders follow `auto_forward_orders` (unless admin-locked OFF), share one guard function (`dropship_routing_service.evaluate_forward_guards`), and claim a single Implesia alert atomically. Ship together with frontend `feat/dropship-order-routing`.

## Done (not live) — Phase 0B private NID / KYC storage (2026-12-01)

- Additive migration `0125` (`down_revision = "0124"`) adds nullable `dropshipper_profiles.nid_front_key` and `nid_back_key`. Legacy `nid_front_url`/`nid_back_url` columns stay untouched but are no longer written or returned.
- Before enabling on testing/staging/production: create a private Cloudflare R2 bucket (zero public domain/access), set `S3_PRIVATE_BUCKET` (plus optional `KYC_S3_*` credentials if separate from `S3_*`), run `alembic upgrade head` (after a fresh backup), run `uv run python -m scripts.migrate_public_nid_to_private` (`--dry-run` first, then `--apply`), verify signed previews in Admin › Dropshipping › Partners, and delete the listed public originals only after approval.

## Done (not live) — Phase 0A-2 storefront Turnstile, white-label isolation & public settings (2026-12-01)

- Branch `feat/p0a-checkout-copy` (no migration): Turnstile verification on `POST /api/v1/public/stores/{slug}/orders` (fail-closed in production, idempotency replay safe), white-label guard skipping Implesia customer notifications on dropship orders, partner-branded SMS + `/s/{slug}/order-status` links, and cached `GET /api/v1/public/dropshipping/settings`.

## Done (not live) — Step 1 storefront publish, 301 slug redirects & diagnostic (2026-12-01)

- Additive migration `0124` (`down_revision` `0123`) adds nullable `dropshipper_stores.published_at` and `dropshipper_store_slug_redirects`.
- Explicit publish/unpublish with readiness checks, audit events, owner-only draft preview endpoints, 301 historical slug redirects, Bangla ASCII slug transliteration, approved-partner guard on incomplete checkout, and read-only admin diagnostic (`GET /api/v1/admin/dropshipping/store-diagnostic`) are on `fix/storefront-publish-404`. Coordinate merge with frontend `fix/storefront-publish-404`.
## Done (not live) — bilingual preferences (2026-11-29)

- Additive migration `0123` (`down_revision` `0122`) adds nullable `users.preferred_language` and `users.admin_preferred_language`. Notifications already store their language on `customer_notifications.language`.
- Preference API and stable customer/partner error codes are in `testing` via `feat/bilingual-i18n`. The storefront dictionaries and the language switch live in the frontend repo. Do not deploy this until that frontend branch is merged with it.

## Open / Pending Next Steps

- **Finish Steadfast Production Rollout (`0112`) on Slasha VPS (`implesia-mart-api`):**
  1. *(Done)* Steadfast API key `implesia-mart-prod` + Webhook `https://mart-api.implesia.com/api/v1/webhooks/steadfast` configured; pre-migration DB snapshot `db-20261125110141.dmp` (`562.4 KB`) succeeded; Phases 23–26 merged to `main`.
  2. Restore clean 33-line formatting (28 original + 5 Steadfast vars) in Slasha `Settings` → `Environment Variables` → **Save Changes**.
  3. Deploy latest `main` in Slasha `Deployments` (runs `alembic upgrade head` → `0112`) and verify healthy Gunicorn startup.
  4. Deploy frontend (`npm run deploy:vinext`) → verify green `Ping` + run **"Sync Delivery Thanas"** on `/admin/orders/courier` + book 1 test parcel.
- **Customer SMS Notifications via SSL Wireless:**
  - Add SSL Wireless provider adapter and connect `SMS_SSLWIRELESS_API_TOKEN` / `SMS_SSLWIRELESS_SID` in `.env.production` once account is active.
- **PATCH product errors:** Bring `PATCH /api/v1/admin/products/{id}` 422 errors in line with `POST`'s Bengali `{"errors": [{"field","message","fix"}]}` contract.
- **Upload size behind production proxy:** Confirm Caddy / Cloudflare limit accepts full 100 MB video gallery saves.
- **Gallery order after save:** New uploads currently append after existing items.
- **Bulk delete and orders / Max quantity low-stock exposure / Slug race / Bengali transliteration / Home media orphan sweep:** Tracked minor backlog items for future hardening.

## Code comments

- No `TODO` / `FIXME` comments in `app/`, `tests/` or `scripts/`.
