# 1-Level Direct Dropshipper Referral Program (`feat/dropshipper-referral-program`, 2026-12-24)

- Additive migration `0166_dropshipper_referral_program.py` (revises `0165`, single head `0166`, working `downgrade()`, backup before apply): adds 6 dynamic referral settings on `dropshipping_settings`, nullable `referral_code` & `referred_by_id` on `dropshipper_profiles`, `dropshipper_referral_rewards` table with unique `(referrer_id, referee_id, reward_type)`, and `'referral_bonus'` in `ck_dropshipper_wallet_transactions_entry_type_known`.
- Endpoints: partner `GET /api/v1/dropshipper/referrals`, `GET /api/v1/dropshipper/referral-code/check`, admin `GET /api/v1/admin/dropshipping/referrals`, and 6 dynamic settings fields in `GET`/`PATCH /api/v1/admin/dropshipping/settings`.
- Automatic savepoint-guarded crediting triggers: (1) T+3 delivery milestone (`settle_matured_pending_profits`) credits both referrer and referee; (2) first paid plan activation (`subscribe_with_wallet` & `admin_approve_plan_payment`) credits monthly/yearly % one-time. Anti-fraud blocks shared user ID, normalized NID, phone, or payout account with `status='blocked_fraud'`.
- Cross-repo: ship with frontend `feat/dropshipper-referral-program`.

# Hybrid Admin Warning / Notice System (`feat/dropshipper-warnings-and-settings-ui`, 2026-12-24)

- Additive migration `0165_dropshipper_warnings.py` (revises `0164`, single head `0165`, working `downgrade()`, backup before apply): adds `warning_count` (`0`) and nullable `last_warning_at` on `dropshipper_profiles`, plus `dropshipper_warnings` audit table with FK indexes.
- Admin endpoints: `POST /api/v1/admin/dropshipping/partners/{profile_id}/warnings` and `GET /api/v1/admin/dropshipping/partners/{profile_id}/warnings`. Partner endpoint: `GET /api/v1/dropshipper/warnings`.
- Issuing a warning increments `warning_count`, sets `last_warning_at`, creates an in-app `dropshipper_warning` notification, and attempts a bilingual email via `email_service` (`dropshipper_warning` template), catching SMTP errors gracefully (`email_sent=False`) and never auto-banning.
- Admin partner list & detail expose `warning_count`, `last_warning_at`, and `advisory_high_risk` (`completed_orders >= auto_suspend_min_orders` and `rto_rate >= auto_suspend_max_rto_percent`).
- Cross-repo: ship with frontend `feat/dropshipper-warnings-and-settings-ui`.

# Dropshipper Policy v1.0 — Defaults, RTO Guard, Mandatory Acceptance & Payout Fees (`feat/dropshipper-policy-v1`, 2026-12-24)

- Additive migration `0164_dropshipper_policy_v1_and_payout_fee.py` (revises `0163`, single head `0164`, working `downgrade()`, backup before apply): adds `trusted_max_rto_percent` (default `30`), `mfs_payout_fee_type` (`'percent'`), `mfs_payout_fee_value` (`0`), `bank_payout_fee_flat` (`0`) on `dropshipping_settings`; nullable `policy_version` + `policy_accepted_at` on `dropshipper_profiles`; `payout_fee_amount` (`0`) + nullable `net_payout_amount` on `dropshipper_payout_requests`; aligns Business plan (`max_external_products=100`, `max_templates=5`, `allow_priority_support=False`, `allow_own_courier_api=False`) and policy defaults (`-300`, `5`, `7` grace days, `15` auto-suspend min orders) without overwriting custom admin values or deleting external products.
- `POST /api/v1/dropshipper/apply` now requires `policy_accepted: true` (`422 policy_not_accepted` otherwise) and stores `policy_version` (default `"v1.0"`) + UTC `policy_accepted_at`.
- `New → Trusted` auto-promotion requires both `delivered_count >= trusted_delivery_threshold` AND partner RTO % `<= trusted_max_rto_percent`.
- `POST /api/v1/dropshipper/payouts` computes and snapshots `payout_fee_amount` and `net_payout_amount` server-side using `Decimal` `ROUND_HALF_UP` (Bank free by default, MFS percent or flat configurable in Admin Dropshipping Settings).
- Cross-repo: ship with frontend `feat/dropshipper-policy-v1`.

# Phase 10G — SEO Technical Fixes (`fix/phase10g-seo-technical`, 2026-12-24)

- Additive migration `0163_phase10g_site_contact_address_hours.py` (revises `0162`, single head `0163`, backup before apply): adds `site_contact.address` and `site_contact.opening_hours` (both empty `""` by default).
- Read-only CLI `uv run python scripts/audit_phase10g_seo.py` reports wrong menu/footer category links, misspelled `home-applinces`, and product brand mismatches without mutating any DB rows.
- Idempotent dry-run CLI `uv run python scripts/fix_category_slug_home_appliances.py` (default dry-run; `--apply` only after Tushar's approval & DB backup) renames `home-applinces` → `home-appliances` and updates saved menu links.
- Cross-repo: ship with frontend `fix/phase10g-seo-technical`.

# Phase 10F follow-up — CMS homepage title & bilingual H1 (`feat/phase10f-category-seo-content`, 2026-12-24)

- Homepage SEO title stays on existing `site_settings.seo_title`. Additive migration `0161_site_settings_home_h1.py` adds nullable `seo_h1_bn` and `seo_h1_en` (`VARCHAR(160)`). Additive migration `0162_payout_method_id_index.py` indexes `dropshipper_payout_requests.payout_method_id`. Single head `0162`; backup before apply.
- `GET /api/v1/site/settings` and admin `GET/PATCH /api/v1/admin/site/settings` return `seo_h1_bn` and `seo_h1_en` as string or `null`. Blank/`null` clears a field.
- Cross-repo: frontend PR #101 reads `seo_title` for homepage `<title>` and `seo_h1_bn` / `seo_h1_en` for homepage H1, and edits them in Admin › Site › SEO.

# Phase 10F — Category SEO Content, Blog Links & Read-Only SEO Audit (`feat/phase10f-category-seo-content`, 2026-12-24)

- Additive migration `0160_phase10f_category_seo_and_blog_links.py` (revises `0159`; head is now `0162` after the homepage H1 and payout-index follow-ups, backup before apply): adds `categories.seo_content` (`JSON`, default `'{}'`) and `blog_posts.related_category_slugs` (`JSON`, default `'[]'`).
- Public `/api/v1/categories/tree` and `/api/v1/categories/{slug}` return resolved `meta_title`, `meta_description`, and `seo_content` (admin-saved → Phase 10F appendix → dynamic category fallback for any future category).
- `BlogPost` admin/public APIs support `related_category_slugs` alongside `related_product_slugs`.
- Read-only dry-run audit (`uv run python scripts/audit_phase10f_seo.py`) reports stale hardcoded prices, missing blog links, and empty categories without rewriting existing catalog/blog rows.
- Default footer no longer includes legacy `category=fashion` / `গর্জিয়াস ড্রেস` or `category=gadgets` / `Trending Gadgets` links.
- Cross-repo: ship with frontend `feat/phase10f-category-seo-content`.

# Phase 10E — Partner Wallet, Billing, Payout-Method Delete & Language (`fix/phase10e-wallet-billing-i18n`, 2026-12-24)

- Exposed additive `payment_method` and `is_admin_granted` on `DropshipperSubscriptionRead` (populated from the latest `DropshipperSubscriptionPeriod`) so free `admin_grant` plans never trigger insufficient-wallet warnings in partner billing.
- Verified `DELETE /api/v1/dropshipper/payout-methods/{id}` returns `204 No Content`, default Hybrid RTO reserve stays `৳500`, and top-up realtime alerts (`dropshipping.alert`) continue firing cleanly.
- No DB migrations (Alembic head stays `0159`).
- Cross-repo: ship with frontend `fix/phase10e-wallet-billing-i18n`.

# Phase 10D — Dropshipper Application, Rejection, Resubmission & KYC (`fix/phase10d-application-kyc`, 2026-12-24)

- Additive migration `0159_dropshipper_resubmitted_at.py` (single head `0159`, backup before apply): adds nullable `dropshipper_profiles.resubmitted_at`. Resubmit sets `resubmitted_at` without modifying `created_at`.
- Preserves deterministic `nid_check_status` / `nid_check_details` when re-applying with unchanged NID images & number.
- Broadcasts `dropshipping.badges` on apply, re-apply, approve, and reject alongside `dropshipping.alert`.
- Records rejection reasons into `DropshipperAdminNote` and surfaces historical `APPLICATION_REJECTED` events in `list_partner_notes`.
- Honors `X-Forwarded-Proto` (`http`/`https`) and configured/trusted `X-Forwarded-Host` for private signed KYC preview URLs (`url=None`, never public).
- Cross-repo: ship with frontend `fix/phase10d-application-kyc`.

# Phase 10C — Products, Catalog & Offline-Order Bugs (`fix/phase10c-products-orders`, 2026-12-24)

- `_enforce_partner_phone_ownership` now matches all BD phone variants (`01...`, `+8801...`, `8801...`) and returns bilingual `message_bn` on `403 fraud_check_phone_not_owned` (B-06 own-phone guard preserved).
- Hardened `_insert_product` whitespace slug handling so new products derive slugs from their own title; verified duplicate rename regenerates `-copy` slugs and preserves `ProductSlugRedirect`. Existing wrong slugs/descriptions were NOT rewritten automatically (DECISION NEEDED).
- Verified `_get_product_for_store` returns each product's own `content["description"]` (Prestige kettle mismatch is stored data from duplication, not a join bug).
- Documented that retail `Product.tiers` bulk discounts are intentionally excluded on partner storefronts (`/s/<slug>`) because partners control their own fixed `selling_price` and margin.
- No DB migrations (Alembic head stays `0158`).
- Cross-repo: ship with frontend `fix/phase10c-products-orders`.

# Phase 10B — Storefront Builder Predictability (`fix/phase10b-storefront-builder`, 2026-12-23)

- Synced `logo_url` across `store.brand_config`, `profile.shop_logo_url`, and `published_version.header_config` on save and publish.
- Renaming a page in `save_draft` updates its default `rich_text` heading when the partner has not set a separate custom heading.
- No DB migrations (Alembic head stays `0158`).
- Cross-repo: ship with frontend `fix/phase10b-storefront-builder`.

# Phase 10A — Release Blockers (`fix/phase10a-release-blockers`, 2026-12-23)

- `GET /api/v1/dropshipper/store/preview` now attaches `resolve_owner_draft_preview_version` to `published_version` (authenticated owner-only), fixing the Live Preview iframe rendering legacy templates instead of current drafts.
- Public `/api/v1/public/stores/{slug}` remains strictly on the last published version until Publish.
- No DB migrations (Alembic head stays `0158`).
- Cross-repo: ship with frontend `fix/phase10a-release-blockers`.

# Daily Handoff & Cross-Device Sync — 2026-12-06

## Storefront page migration and admin password helper

- Alembic head is `0147` (`0147_store_version_created_by_index.py`, revises `0146`). It only adds `ix_store_versions_created_by`. FAQ store pages are `page_type=custom`, which the existing check constraint allows. `faq` was never a page type, so that bug did not need a constraint change.
- Re-run on staging: `python -m scripts.migrate_storefront_pages_and_links` (dry-run), then the same command with `--apply`. A failed store rolls back on its own; already committed stores stay.
- Reset one admin password without printing it: set `NEW_USER_PASSWORD`, then `python -m scripts.set_user_password --email <email>` and, after the dry-run looks right, add `--apply`. Stdout on success is `updated: <email>`.
- Staff login is `POST /api/v1/auth/login` with `{"email","password"}`. It does not use Turnstile. `email_verified_at` (added nullable in `0127`) is not required. Migrations `0127`–`0146` add no other `users` columns and do not change `is_active` or the password hash. An admin from 2026-12-02 can still log in when the account is active, the password matches, and the role is still staff (`superadmin`, `editor`, or `viewer`).

# Daily Handoff & Cross-Device Sync — 2026-12-03

## Testing readiness (`fix/testing-readiness`)

- Migration `0138_fk_indexes_and_starter_templates.py` (`down_revision = "0137"`, single head `0138`): indexes on the eight foreign keys added in phases 4B–6B, and `max_templates = 1` for Starter rows that were still `NULL`. Paid plans stay `NULL` (unlimited). No deletes.
- `POST /api/v1/admin/dropshipping/catalog/pricing-rules/preview` requires `dropshipping:write`.
- Public dropshipping settings omit `rto_fixed_fee`. The storefront must not read that field from the public payload.
- `testing` now contains `main`'s history. The only merge conflict was `app/models/dropshipping.py`, resolved by keeping testing's model.

# Daily Handoff & Cross-Device Sync — 2026-12-02

## Phase 3B — Background Scheduler, Expiry Reminders, Order Hold & Nightly Summary (`feat/p3b-scheduler-expiry`)

- Migration `0129_scheduler_expiry_hold.py` (`down_revision = "0128"`, single head `0129`): adds `scheduled_job_configs`, `scheduled_job_runs`, `dropshipper_account_events`, expiry policy/reminder/timeout columns on `dropshipping_settings`, reminder/hold columns on `dropshipper_subscriptions`, and `orders.partner_reminded_24h_at`.
- In-process async `scheduler_service.BackgroundScheduler` started in `app/main.py` lifespan with Redis distributed locks (skips & logs if Redis is down).
- Unified `dropship_expiry_service.evaluate_subscription_lifecycle` shared by hourly job and lazy resolution; supports `downgrade_to_free` and `hold_new_orders` (never holds in launch mode, never blocks in-flight orders or withdrawals, releases on renewal).
- Pending-partner 24h reminder + 48h auto-cancel through `order_service.update_order` (restores stock + coupon), plus 21:00 Asia/Dhaka nightly Telegram summary.
- Cross-repo: ship with frontend `feat/p3b-scheduler-expiry`. No new env vars required.
## Phase 4A — Subscription History, Dynamic Plans & Launch Free Mode (`feat/p4a-plans-history`)

- Migration `0130_plans_history_launch_mode.py` (`down_revision = "0129"`, single head `0130`): adds append-only `dropshipper_subscription_periods` and `dropshipper_account_events`, additive plan columns (`name_bn`, `description_bn`, `monthly_price_tbd`, `yearly_price_tbd`, `max_templates`, `allow_ad_profit_analytics`, `allow_priority_support`, `is_public`, `highlight_badge`), and settings (`subscription_grace_days`, `launch_free_mode`, `launch_notice_days`, `launch_free_ends_at`).
- Central `app/services/dropship_history_service.py` records all account/subscription/wallet events and strips secret/NID metadata keys.
- Idempotent backfill script: `uv run python scripts/backfill_dropship_history.py` (`--dry-run` default, `--apply` to persist).
- Launch Mode ("Free for all"): hides paid plans when ON, unlocks all features for approved partners, and starts a configurable `launch_notice_days` (default 14d) countdown when turned OFF before soft-downgrading without data loss.
- Cross-repo: ship with frontend `feat/p4a-plans-history`. No new env vars required.
## Admin Dropshipper Console (`feat/admin-dropshipper-console`)

- Migration `0131_admin_dropshipper_console.py` (`down_revision = "0130"`, single head `0131`): adds `dropshipper_admin_notes`, `dropshipper_subscription_periods`, `dropshipper_account_events`, and `dropshipper_subscriptions.order_hold_active`.
- Mounted `/api/v1/admin/dropshipping/console/*` behind RBAC `dropshipping:read`/`write` with audited writes (`grant-plan`, `notes`) and formula-safe `.xlsx` exports across partners, orders, subscriptions, events, wallet adjustments, partner performance, and inventory demand.
- Cross-repo: ship with frontend `feat/admin-dropshipper-console`. No new env vars.
## Dropship Inventory Reports & Catalog Excel Import (`feat/dropship-inventory-reports`)

- Migration `0132_dropship_inventory_reports.py` (`down_revision = "0131"`, single head `0132`): adds `notify_partners_on_low_stock`, `low_stock_threshold`, `default_reorder_lead_days` on `dropshipping_settings` and `dropship_catalog_import_batches` for one-click undo.
- Mounted `/api/v1/admin/dropshipping/inventory/*` (demand vs stock, per-partner products, held awaiting-partner orders, `.xlsx` exports, and validated catalog Excel template/preview/confirm/undo).
- Partner storefront checkout (`public_create_order`) now rejects out-of-stock Implesia items (`409 out_of_stock`).
- Cross-repo: ship with frontend `feat/dropship-inventory-reports`. No new env vars.
## Phase 4B — Dropshipper Portal UX (`feat/p4b-portal-ux`)

- Migration `0133_p4b_portal_ux.py` (`down_revision = "0132"`, single head `0133`): adds `dropshipping_settings.onboarding_help_video_url`, `dropshipper_profiles.onboarding_dismissed_at` / `onboarding_store_shared_at`, and `dropshipper_payout_account_change_requests`.
- Mounted `/api/v1/dropshipper/onboarding*`, `/catalog/bulk-add`, `/orders/bulk-confirm`, `/billing/history`, and `/wallet/payout-account-change`.
- Cross-repo: ship with frontend `feat/p4b-portal-ux`. No new env vars.
## Phase 5A — Public Dropshipping Landing & Safe Catalog Preview (`feat/p5a-landing`)

- Migration `0134_p5a_landing.py` (`down_revision = "0133"`, single head `0134`): adds landing review-time, launch-mode, and calculator-example columns on `dropshipping_settings` plus `dropshipper_plans.is_price_tbd`.
- `GET /api/v1/public/dropshipping/catalog-preview`: rate-limited, 60s Redis-cached, exposes ONLY `id`, `title`, `image`, `retail_price`, `estimated_profit_min`, `estimated_profit_max` (never cost, wholesale, stock, or internal fields).
- `GET /api/v1/public/dropshipping/settings`: includes live `active_catalog_count`, `active_partners_count` (only when `>= 10`), RTO summary, review-time text, and launch-mode flags.
- Cross-repo: ship with frontend `feat/p5a-landing`. No new env vars required.
## Phase 5B — Home Dual Strip Toggle & Review Time (`feat/p5b-nav-signup`)

- Migration `0135_p5b_nav_signup.py` (`down_revision = "0134"`, single head `0135`): adds `show_home_dual_strip` (default `true`) and `approval_review_time_bn/en` on `dropshipping_settings`.
- Exposed on admin settings read/update (audited + invalidates `pub:dropshipping:settings`), partner settings summary, and public settings.
- Cross-repo: ship with frontend `feat/p5b-nav-signup`. No new env vars required.
## Phase 6A — Admin Dropshipping Automation (`feat/p6a-admin-automation`)

- Migration `0136_p6a_admin_automation.py` (`down_revision = "0135"`, single head `0136`): adds `dropship_catalog_change_batches` and 6 eligibility/risk columns on `dropshipping_settings` (`auto_suspend_enabled` default `false`).
- Mounted 9 RBAC endpoints under `/api/v1/admin/dropshipping`: `/catalog/pricing-rules/preview`, `/catalog/pricing-rules/apply`, `/catalog/bulk-toggle`, `/catalog/batches`, `/catalog/batches/{batch_id}/undo`, `/payouts/export.xlsx`, `/payouts/bulk-paid/preview-xlsx`, `/payouts/bulk-paid`, and `/risk/evaluate-auto-suspend`.
- Partner list exposes `cancelled_count`, `cancel_rate`, and advisory `auto_forward_eligible`; admin order desk exposes `call_to_confirm_flag` for the first N orders of new partners.
- Cross-repo: ship with frontend `feat/p6a-admin-automation`. No new env vars required.
## Phase 6B — Customer Self-Service, Product XML Feed & Consolidated Docs (`feat/p6b-customer-feed`)

- Migration `0137_p6b_customer_feed.py` (`down_revision = "0136"`, single head `0137`): adds `customer_return_requests`.
- Self-cancel (`POST /api/v1/customer/orders/{number}/cancel`, `"new"` only, canonical `order_service.update_order`), return/replacement (`POST /api/v1/customer/orders/{number}/return` + private photo upload via `private_kyc_storage` + Telegram alert + Admin Returns Queue `/api/v1/admin/orders/returns`, **no automatic refund**), reorder (`POST /api/v1/customer/orders/{number}/reorder` at live prices), and public XML product feed (`GET /api/v1/feeds/products.xml`, 60s Redis cached).
- New env var: `RETURN_WINDOW_DAYS=3` (1–30 days).
- Consolidated dropshipping rules reference added to `docs/BUSINESS_LOGIC.md`.
- Cross-repo: ship with frontend `feat/p6b-customer-feed`.

## Phase 2 — Email Service, Password Reset & Email Verification (`feat/p2-email-password-reset`)

- Migration `0127_email_auth_tokens.py` (`down_revision = "0126"`, single head `0127`): adds nullable `users.email_verified_at` and `user_auth_tokens` table (SHA-256 token hashes only).
- `app/services/email_service.py`: async `aiosmtplib` sender with central bilingual (`bn`/`en`) text + HTML template registry (`password_reset`, `password_changed`, `email_verification`; future steps add plan reminders here). Unconfigured `SMTP_HOST` skips safely (`ENVIRONMENT=local` prints console link only). Gmail SMTP limit: ~500 emails/day.
- `app/services/auth_token_service.py` + `app/api/v1/endpoints/customer_auth.py`: forgot-password (generic 200, timing floor, Turnstile, IP + identifier rate limits, staff excluded), reset-password (single-use, full session revocation, `password_changed` email), and email verification.
- Dropshipper apply (`POST /api/v1/dropshipper/apply`) requires email on account or in payload (`422 email_required_for_dropshipper`).
- Cross-repo: ship with frontend `feat/p2-email-password-reset`.
## Phase 3A — Dropshipping Notifications, Sidebar Badges & Preferences (`feat/p3a-notifications`)

- Migration `0128_dropship_notification_prefs.py` (`down_revision = "0126"`, single head `0127`; renumber to `0128` if `feat/p2-email-password-reset` merges first).
- Central service: `app/services/dropship_notification_service.py` + `STAFF_DROPSHIPPING_CHANNEL` (`rt:staff:dropshipping`) + optional `TELEGRAM_DROPSHIP_CHAT_IDS` fallback to `TELEGRAM_CHAT_IDS`.
- Full notification matrix documented in `docs/BUSINESS_LOGIC.md`. Order routing alerts (`dropship_routing_service.py`) and retail flows untouched.
- Cross-repo: ship with frontend `feat/p3a-notifications`.

---

# Daily Handoff & Cross-Device Sync — 2026-12-01

## Dropship Order Routing (`feat/dropship-order-routing`)

- Migration `0126_dropship_order_routing.py` (`down_revision = "0125"`, single head `0126`): adds `auto_forward_locked*` on `dropshipper_profiles` and `implesia_alerted_at`/`forwarded_source` on `orders`.
- Shared guard + atomic single-alert claim live in `app/services/dropship_routing_service.py`.
- Switch ON: immediate `sent_to_implesia` (`status=new`), 1 DROPSHIP Telegram/push/realtime alert (`auto-forwarded`), partner info notification; guard failure holds as `pending_partner` with partner reason alert and 0 Implesia alerts.
- Switch OFF / Admin locked OFF: `pending_partner`, 0 Implesia alerts, excluded from `/admin/orders/new`, `/ready-to-pack`, and `/print-data`; partner gets Confirm & Send alert; manual confirm fires 1 `partner-confirmed` alert.
- Cross-repo: ship with frontend `feat/dropship-order-routing`. No new env vars required.

## Phase 0B — Private NID / KYC storage (`feat/p0b-private-kyc`)

- Migration `0125` (`down_revision = "0124"`, single head `0125`) adds nullable `nid_front_key` and `nid_back_key` on `dropshipper_profiles`. Legacy `nid_front_url`/`nid_back_url` columns remain intact for safe rollback but are never written or returned.
- NID photos go only to `S3_PRIVATE_BUCKET` (optional `KYC_S3_*` credentials fall back to `S3_*`) or local non-public `PRIVATE_MEDIA_ROOT` outside `MEDIA_ROOT` in dev/test. Production refuses NID uploads with `503 kyc_storage_not_configured` if unconfigured.
- Signed URLs (strictly `<= 600s`) are served only via `GET /api/v1/admin/dropshipping/partners/{profile_id}/nid-urls` (`dropshipping:read`) and `GET /api/v1/dropshipper/me/nid-urls` (owner-only).
- Migration script: `uv run python -m scripts.migrate_public_nid_to_private` (dry-run default) and `--apply` (verifies every copy before updating DB keys; never deletes public originals; outputs `public_originals_for_later_deletion`).
- Cross-repo: frontend branch `feat/p0b-private-kyc` consumes `nid_front_token`/`nid_back_token` and the signed URL endpoints. Ship both branches together.

## Phase 0A-2: Partner storefront Turnstile, white-label isolation & public settings (`feat/p0a-checkout-copy`)

- No Alembic migration of its own. After the storefront publish merge, the single head is `0124` (`down_revision = "0123"`).
- `POST /api/v1/public/stores/{slug}/orders` enforces `turnstile.verify_checkout` (fail-closed in production, skips on idempotency replay).
- `notification_service.create_order_status_notification` returns `None` when `order.dropshipper_id is not None` (zero Implesia notifications/push for dropship orders even on phone match).
- `customer_notify` uses partner brand name and `{ADMIN_BASE_URL}/s/{store_slug}/order-status?number=...` for dropship orders (never `"Implesia"` or `/order-status`).
- Added public cached `GET /api/v1/public/dropshipping/settings` for live terms on `/dropshipping`.
- Cross-repo: pair with frontend branch `feat/p0a-checkout-copy`.

## Step 1: Storefront Publish & 404 Fix (`fix/storefront-publish-404`)

- Single Alembic head `0124` (`down_revision = "0123"`).
- Added `dropshipper_stores.published_at` (nullable) and `dropshipper_store_slug_redirects` (301 old-slug history).
- Added explicit `POST /api/v1/dropshipper/store/publish`, `POST /unpublish`, `GET /readiness`, owner-only `GET /preview*`, and read-only admin `GET /api/v1/admin/dropshipping/store-diagnostic`.
- Enforced ASCII slug transliteration for Bangla/non-ASCII shop names and approved-partner check on `incomplete-checkout`.
- Cross-repo: pair with frontend branch `fix/storefront-publish-404`.
---

# Daily Handoff & Cross-Device Sync — 2026-11-29

## Bilingual UI (bn/en) — backend half

Migration `0123` (`down_revision` `0122`) adds nullable `users.preferred_language` and `users.admin_preferred_language`. `NULL` means “use the surface default”. Notifications keep using the existing `customer_notifications.language` column (Bangla when the user has no preference).

Own-preference routes: `GET`/`PATCH /api/v1/auth/preferences` and `GET`/`PATCH /api/v1/customer/preferences`. Portal switch writes `preferred_language`. Admin switch writes `admin_preferred_language`.

### How to add a translated string

UI copy is not stored in this API. Add it in the frontend repo (`implesia-mart`) dictionaries only:

1. Add the same key to the English dictionary and the Bangla dictionary.
2. Use that key from the component (`t("section.key")`). Do not hardcode the sentence in the component.
3. Keep COD, bKash, Nagad, Steadfast, and OTP as they are. Keep order numbers, phones, and amounts in Western digits. Show money as ৳.
4. If a new API error must be translated, return a new stable `error.code` from `AppError(..., code="...")` and map that code in the frontend dictionary. Do not send Bangla in the API `message`.
5. A notification that a customer or partner reads must be rendered with `notification_service.resolve_user_language` and stored with that `language` value.

Cross-repo: the frontend branch `feat/bilingual-i18n` consumes this API. Do not ship one without the other. Do not deploy, and do not run this migration on production from this branch.

---

# Daily Handoff & Cross-Device Sync — 2026-11-25

> **Status update (2026-11-24):** This handoff was written on 2026-11-22. Production is no longer waiting on migrations `0100`–`0107`. As of 24 Nov 2026 the production API is on `main` `87b65c2` at Alembic `0109`. For current planning and release facts, read the frontend repo: `docs/README.md`, `docs/planning/`, and `docs/ops/RELEASE_LOG.md`.

> **Purpose:** Single source of truth for resuming work seamlessly between **Home Laptop** and **Office PC** via Git without copying local AI chat databases.
> **Language Preference (Tushar):** Communicate with Tushar in **Bengali (বাংলা)** in chat sessions. Storefront & Customer Dashboard UI text is in **English**.
> **Core Scale Mandate (ALWAYS KEEP IN MIND):**
> - Target scale: **10,000+ active visitors/users** and **1,000+ sellers/dropshippers**.
> - Every schema, SQL query, index, cache, and WebSocket worker must be designed for high concurrency (zero N+1 queries, composite indexes, Redis Pub/Sub across multi-worker Gunicorn/Uvicorn, strict RBAC isolation).

---

## 1. Completed Backend Work — 2026-11-25 (Phases 23–24, Local Verified, Pending Production Deploy)

### Phase 23 — Hardened Steadfast Merchant API Client & Courier Operations (Migration `0112`)
- **Additive Migration `0112_steadfast_courier_integration.py` (Single Alembic head `0112`, `down_revision = "0111"`):**
  - Created `courier_shipments` (partial unique index on non-null `consignment_id`, `cod_amount >= 0`, `tracking_events` & `raw_payload` JSONB/JSON), `courier_webhook_events` (`event_key` unique), and `courier_locations` (unique `(provider, district, police_station)`), and widened `order_activities.action` CHECK (`courier_booked`, `courier_webhook`, `return_requested`).
- **Hardened `SteadfastClient` (`app/services/courier/steadfast_client.py`):**
  - Input sanitizer (`{};<>$` → spaces) & exact Steadfast length caps, Redis-backed 3-strike 10-minute `401` circuit breaker (never retries 401), 60s Redis caches, per-item HTTP 200 payload inspection for bulk booking, and upgraded `SteadfastProvider` (`/fraud_check/score/{phone}` with 404 fallback).
- **Courier Operations & Public Locations (`admin_courier.py`, `steadfast_service.py`, `delivery.py`):**
  - Mounted `/api/v1/admin/courier/steadfast/*` (`ping`, `orders/{id}/book`, `orders/bulk-book`, `orders/{id}/refresh-status`, `orders/{id}/tracking`, `pickup-request`, `return-requests`, `overview`, `sync-locations`) + public cached `GET /api/v1/delivery/locations`.

### Phase 24 — Webhook Automation, Superadmin COD Reconciliation & Customer Live Tracking
- **Webhook Receiver (`app/api/v1/endpoints/webhooks.py`, `steadfast_webhook_service.py`):**
  - `POST /api/v1/webhooks/steadfast` with constant-time `STEADFAST_WEBHOOK_SECRET` auth (fails closed when unset) and deterministic `courier_webhook_events` idempotency.
  - Strict accounting rules: never finalizes on `*_approval_pending`; auto-transitions confirmed `delivered` orders (setting `delivered_at` + customer notification + WS + Web Push); flags `partial_delivered` without overwriting totals; sets `is_return_received=True` ONLY on `cancelled_return_received` or `partial_delivered_return_received`; alerts + optional Telegram on `hold`/`exceptional`.
- **Superadmin-Only Finance & COD Reconciliation (`steadfast_finance_service.py`, `admin_courier.py`):**
  - Strictly `RequireSuperadmin` (`403` for editors/viewers): `GET /balance`, `GET /payments` (paginated), `GET /payments/{id}` (zero-N+1 parcel cross-match), `POST /payments/{id}/reconcile` (atomic, idempotent COD settlement + `COURIER_COD_RECONCILED` audit event).
- **Live Customer & Public Tracking (`tracking_presenter.py`, `customer_purchased_service.py`, `order_service.py`):**
  - Enriched `GET /api/v1/customer/orders/{number}/tracking` and `POST /api/v1/orders/lookup` with `tracking_url` and sanitized `live_events` (60s cached on demand; never leaks `*_approval_pending`, `fraud_score`, `merchant_reports`, or internal notes).

### Already Live in Production (Migrations `0093`–`0111`)
- Inventory (`0093`), Reports (`0094`), Coupons (`0096`), Orders Desk (`0097`–`0098`), SEO (`0099`), Customer Auth/Reviews/Notifications (`0102`–`0104`), SaaS Accounting & Safe Delete (`0105`), Dynamic RBAC (`0106`–`0108`), Customer Phone Report (`0109`), Real-Time WS + Redis Pub/Sub & Communication Engine (`0110`), and Web Push (`0111`).

---

## 2. Steadfast Production Rollout Checklist (Slasha VPS — In Progress)
1. **Steadfast Merchant Portal (`https://steadfast.com.bd`) — DONE:** API key `implesia-mart-prod` created and Webhook `https://mart-api.implesia.com/api/v1/webhooks/steadfast` saved with Bearer secret.
2. **Pre-Migration DB Backup — DONE:** PostgreSQL 16 snapshot `db-20261125110141.dmp` (`562.4 KB`) completed with status **Succeeded** in Slasha (`implesia-mart-api` → `Services` → `db` → `Backups`).
3. **GitHub `main` — DONE:** `feat/phases-23-26-steadfast-courier` verified and merged into `main` (`19c8207`).
4. **Slasha Environment Variables (NEXT — Before Deploy):** Restore clean newline formatting for all 33 variables (28 original + `COURIER_CHECK_ENABLED=true`, `STEADFAST_BASE_URL=https://portal.packzy.com/api/v1`, `STEADFAST_API_KEY`, `STEADFAST_SECRET_KEY`, `STEADFAST_WEBHOOK_SECRET`) in `implesia-mart-api` → `Settings` → `Environment Variables` → **Save Changes** (no deploy triggered yet; live app still healthy on `ade799b`).
5. **Deploy Backend (`0112`):** Deploy latest `main` in Slasha `Deployments` (`scripts/start.sh` automatically runs `alembic upgrade head` → `0112`) and verify healthy logs.
6. **Deploy Frontend:** Run `npm run deploy:vinext` from `implesia-mart` (`main`) on Cloudflare Workers.
7. **Live Smoke Test:** Open `https://mart.implesia.com/admin/orders/courier` → verify green `Ping` (`GET /api/v1/admin/courier/steadfast/ping`) → click **"Sync Delivery Thanas"** → book 1 test parcel → verify webhook delivery, customer tracking, and superadmin balance/payouts.

---

## 3. Next Milestone Backlog
- **SaaS Dropshipping / Seller Portal (Milestone 2/3):** Seller registration & KYC → Admin approval → Seller Portal (catalog sync, orders, commissions, payouts, seller live chat).
- **SSL Wireless SMS Credentials:** Add provider adapter + production credentials when ready.


## Phase 0 (MP00) — Read-Only Staging/Prod Smoke Checks (DevOps Runbook, 2026-12-06)

No database migration in Phase 0 (Alembic head stays `0138`). Run the read-only smoke check script against staging or production after deploy (GET requests only, never writes data, never prints tokens or phone numbers):

```bash
SMOKE_ADMIN_TOKEN="<staff-jwt>" \
SMOKE_PARTNER_TOKEN="<partner-jwt>" \
uv run python scripts/smoke_check_readonly.py \
  --api-base https://implesia-mart-api-staging.72.60.199.155.sslip.io \
  --site-base https://implesia-mart-staging.implesiaitltd.workers.dev \
  --published-slug <known-live-store-slug> \
  --unpublished-slug nonexistent-smoke-check-store-404
```

Verifies:
1. Admin & partner dropshipping APIs return **no** public `/media` NID URLs.
2. Published `/s/<slug>` (and `/api/v1/public/stores/<slug>`) returns `200`; unpublished/unknown returns `404`.
3. Admin Orders filters (`status`, `date_from`/`date_to`, `search`) return `200` with valid list shape.
