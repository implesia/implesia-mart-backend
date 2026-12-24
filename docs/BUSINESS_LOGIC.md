# Business logic

Rules enforced by the API, per feature. Code locations are given so the rule can be checked. Update this file whenever a rule changes.

## Roles and access

- Staff roles: `superadmin` > `editor` > `viewer` (`app/api/deps.py`, `require_role`). The `roles` table also keeps the legacy slugs `super_admin`, `admin`, and `staff` so an old `users.role` value satisfies `fk_users_role_roles`. Those three do not grant admin access and are not system roles. Migration `0108` inserts them, plus any other value already stored on `users.role`, with `ON CONFLICT DO NOTHING`. Existing role rows and user rows are not updated.
- Admin writes need `editor` or higher, or a dynamic grant of `read_write` or `full` on that module. A built-in `viewer` with only `read_only` gets 403 on writes.
- These modules were editor-only on every method, including GET: dashboard, products (including cost price), inquiries, CMS, carts, and the order desk. A built-in `viewer` with only `read_only` still gets 403 there. `read_write` or `full` opens the module. `editor` and above still pass with `read`. `GET /admin/orders/new`, `GET /admin/customers/report`, and `POST /admin/customers/report/courier-check` stay open to a viewer who can read orders. Other writes stay 403.
- A viewer may read reports, inventory, coupons, delivery rates, pricing settings, and reviews.
- Users and audit events need `superadmin`.
- Shoppers may browse and check out as guests (guest carts use the `X-Cart-Token` header) or sign in with a `customer` role account (`Authorization: Bearer …`) for persistent account carts, order history, notifications, and verified product reviews.

## Fake-Order & Return-Risk Check (Phase 1 / F1)

Code: `app/services/order_risk_service.py`, `app/api/v1/endpoints/admin_customers.py`, `app/api/v1/endpoints/dropshipper_orders.py`, `app/api/v1/endpoints/admin_orders.py`, `app/services/dropshipper_hybrid_service.py`, `app/services/order_service.py`.

- **Fail-open design**: risk lookup never blocks checkout or normal ordering when a courier API is slow, rate-limited, or unavailable. A per-provider circuit breaker skips repeated failing calls and falls back to own-DB history or `"unknown"`.
- **Two signals combined**:
  1. **Own-DB aggregate history** (`orders` indexed on `(phone, created_at)`): normalized BD phone (`01XXXXXXXXX` / `+880` / `880`) counts delivered, returned, cancelled (all-time & 90d), and 24-hour cross-store order velocity (cached 60s in Redis).
  2. **Courier success ratio**: reuses the existing courier adapter stack (`SteadfastProvider`, `PathaoProvider`, `RedxProvider`, `GenericProvider`) with configurable cache retention (`risk_cache_retention_hours`, default `72`).
- **Admin-configurable thresholds** (`dropshipping_settings`, no redeploy needed): `risk_min_finished_parcels=3`, `risk_high_success_below_pct=50`, `risk_medium_success_below_pct=80`, `risk_own_db_rto_high_count=2`, `risk_own_db_rto_medium_count=1`, `risk_velocity_24h_limit=3`, `risk_require_advance_on_high=false` (default OFF), `risk_cache_retention_hours=72`.
- **Privacy & audit**: partner endpoint (`GET /api/v1/dropshipper/risk-check`) returns aggregate counts + bilingual reasons only — never raw courier fields or cross-store customer PII. All risk lookups and overrides mask customer phone numbers (`017****5678`) in logs and `audit_events`.
- **Optional high-risk advance gate (default OFF)**: when `risk_require_advance_on_high=true`, forwarding (`send-to-implesia`) or confirming/shipping a high-risk order without `paid_amount > 0` or `advance_amount > 0` returns `422 high_risk_advance_required` unless an admin records an audited override (`POST /api/v1/admin/orders/{order_id}/risk-advance-override`, reason required).
## Transparent Wallet Ledger & Fixed Payout Schedule (Phase 2 / F5)

Code: `app/services/dropship_wallet_service.py`, `app/services/dropship_payout_schedule_service.py`, `app/services/scheduler_service.py`, `scripts/backfill_wallet_running_balances.py`.

- **Immutable append-only ledger**: every wallet movement creates a `DropshipperWalletTransaction` row with a unique `idempotency_key` and `running_balance` (bucket balance after the entry). Existing profit formulas and return/RTO rules are unchanged. Historical rows can be backfilled safely with `scripts/backfill_wallet_running_balances.py` (dry-run by default; `--apply` fills only `NULL` `running_balance` cells).
- **Daily ledger reconciliation**: `wallet_ledger_reconciliation` (03:00 Asia/Dhaka) and `POST /api/v1/admin/dropshipping/wallets/reconcile` replay every partner's append-only ledger across `pending`, `available`, and `locked` buckets and alert admin on any mismatch against `DropshipperProfile` counters.
- **Fixed payout schedule & security**: configured in `dropshipping_settings` (`payout_weekdays="mon,thu"`, `payout_cutoff_hour_dhaka=14`, `payout_holidays=""`, `payout_account_change_cooldown_hours=48`), plus optional per-plan `dropshipper_plans.min_withdrawal_amount` override. Payout requests go strictly to the partner's verified payout account (`422 payout_account_not_verified` on mismatch), respect account-change pending/cooldown blocks (`422 payout_account_change_pending` / `payout_account_change_cooldown`), deduplicate via `Idempotency-Key`, queue onto `scheduled_payout_date` (skipping holidays), and allow partner self-cancel strictly before cutoff (`POST /api/v1/dropshipper/payouts/{id}/cancel`). Account numbers are masked (`017****5678`) in logs, notifications, and audit metadata.
- **Order returned after release (debt rule)**: if an order is returned after its pending profit was already unlocked, the RTO shipping fee is deducted from `available_balance` (allowed down to `negative_wallet_limit`, default `-200 BDT`, below which new orders are blocked until cleared by future earnings or a top-up).
## Partner-Branded Invoice & Packing Slip (Phase 3 / F3A)

Code: `app/services/order_admin_service.py` (`_build_print_orders`, `partner_print_data`), `app/api/v1/endpoints/dropshipper_orders.py`, `app/services/courier/steadfast_service.py`.

- **Automatic white-label branding**: both admin (`POST /api/v1/admin/orders/print-data`) and partner (`POST /api/v1/dropshipper/orders/print-data`) print endpoints share `_build_print_orders`. Dropship orders automatically receive partner shop name, logo, helpline phone, optional shop address, plan-gated `hide_powered_by`, and safe `tracking_page_url` (`/s/{slug}/order-status?number=...` when published) — never Implesia branding, wholesale prices, cost, or profit. Retail orders keep the existing Implesia invoice unchanged.
- **Access control**: `POST /api/v1/dropshipper/orders/print-data` strictly filters by `Order.dropshipper_id == user.id`; any foreign or retail order ID is returned in `missing`.
- **Courier sender note**: Steadfast single & bulk booking prefixes `From: {white_label_shop_name}` into the `note` field for dropship orders without changing the merchant account.

## Email service, password reset & email verification

Code: `app/services/email_service.py`, `app/services/auth_token_service.py`, `app/models/auth_token.py`, `app/api/v1/endpoints/customer_auth.py`.

- **Reusable async sender**: uses `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` (`SecretStr`), `SMTP_TLS`, `SMTP_TIMEOUT_SECONDS`, `EMAIL_FROM`, `EMAIL_FROM_NAME`. Brevo SMTP relay (`smtp-relay.brevo.com:587`) keeps using those `SMTP_*` values. When `BREVO_API_KEY` is set, mail is sent with `POST` `BREVO_API_URL` (default `https://api.brevo.com/v3/smtp/email`) and the `api-key` header; otherwise SMTP is used when `SMTP_HOST` is set. `email_service.is_configured()` and `settings.emails_enabled` are true when either the Brevo API key or `SMTP_HOST` is set. Sends in FastAPI background tasks and never logs API keys, SMTP credentials, or raw tokens. When neither transport is configured, sending is skipped safely; only `ENVIRONMENT=local` prints the reset/verify link to the console. All templates live in `email_service.EMAIL_TEMPLATES` with bilingual (`bn` default, `en` opt-in) plain-text + HTML renderers.
- **Customer order confirmation**: after a newly committed public `POST /api/v1/orders`, when `EMAIL_ORDER_CONFIRMATION_ENABLED` is true (default) and the order has a valid email, the API queues bilingual `order_confirmation` with order number, customer name, items, subtotal, delivery charge, total (BDT), payment method, and `{ADMIN_BASE_URL}/order-status?number={order_number}` when `ADMIN_BASE_URL` is set. Scheduling or sending failure never fails checkout. Idempotent replays and later status changes do not send this email. `EMAIL_ORDER_STATUS_UPDATES_ENABLED` defaults to false; customer emails are not sent on subsequent status transitions.
- **Gmail daily sending limit**: standard Gmail SMTP + App Password accounts are limited to ~500 emails/day (Google Workspace ~2,000/day). Move to a dedicated transactional SMTP provider before daily volume approaches ~400/day.
- **Forgot password (`POST /api/v1/customer/auth/forgot-password`)**: accepts email or phone + Turnstile token; rate-limited per IP (`RATE_LIMIT_PASSWORD_RESET_IP`, default `5/hour`) and per normalized identifier (`RATE_LIMIT_PASSWORD_RESET_IDENTIFIER`, default `3/hour`). Always returns the exact same generic 200 response with a timing floor so account existence and email presence cannot be enumerated. Staff/admin accounts (`STAFF_ROLES`) are strictly out of scope (no token created, no email sent).
- **Single-use hashed tokens (`user_auth_tokens`)**: tokens have ≥32 random bytes (`secrets.token_urlsafe(32)`), only the SHA-256 hex digest is stored, expiry defaults to `PASSWORD_RESET_TOKEN_TTL_MINUTES` (30 min) for reset and `EMAIL_VERIFICATION_TOKEN_TTL_MINUTES` (1440 min) for verification, issuing a new token revokes all older unused tokens of the same `(user_id, purpose)`, and using a token marks `used_at` (single use).
- **Reset completion (`POST /api/v1/customer/auth/reset-password`)**: enforces existing password policy (6–72 chars), updates password hash, marks token used, revokes ALL active user sessions and refresh tokens (`refresh_token_service.revoke_user_sessions`), records `PASSWORD_RESET_COMPLETED` audit event, and sends a bilingual `password_changed` email with Asia/Dhaka timestamp.
- **Email on file & verification**: registering with an email schedules a verification email; changing or clearing email via `PATCH /api/v1/customer/profile` resets `users.email_verified_at = NULL`; `GET /api/v1/customer/profile` and `GET /api/v1/customer/dashboard-summary` serialize that column as `email_verified_at`; `POST /api/v1/customer/email/send-verification` sets `already_verified` from the same column; `POST /api/v1/dropshipper/apply` requires an email either already on `user.email` or supplied in the apply payload (`422 email_required_for_dropshipper`).

## Storefront Section Engine & Versioned Draft/Publish (Phase 6)

Code: `app/models/storefront_engine.py`, `app/services/storefront_section_registry.py`, `app/services/storefront_engine_service.py`, `app/api/v1/endpoints/dropshipper_storefront_engine.py`, `scripts/backfill_storefront_versions.py`.

- **Templates & Entitlements**: `store_templates` holds display metadata and tier (`free` | `business`). Every write path uses `resolve_storefront_entitlements` + `assert_can_use_template` + `assert_page_limits`. Free templates are available on all plans; Business/multi-page templates and custom pages (`max_custom_pages`) require the Business plan (or active Launch Mode).
- **Versioning**: Each store has at most one `draft` version (`store_versions`). Publishing creates an immutable `published` version, archives the prior published version, updates `dropshipper_stores.published_version_id`, and retains up to `plan.max_published_versions` (default 10) historical versions.
- **Server-side Validation & Sanitization**: Every section is validated against the 23-type `SECTION_REGISTRY` (14 general + 9 PDP): known types, valid variants, `allowed_pages`, `max_sections_per_page`, block caps, link kind safety (`page_ref`, `product`, `category`, `https`, `tel`, `mailto`, `whatsapp`), `/media/...` image storage restriction, and strict allow-list HTML sanitization (strips `<script>`, `<iframe>`, `on*` inline handlers, `javascript:`/`data:` URLs).
- **Legacy Compatibility**: `GET /api/v1/public/stores/{slug}` attaches `published_version` when `published_version_id` is set and returns `None` otherwise so existing stores render from legacy columns unchanged. `scripts/backfill_storefront_versions.py` (dry-run by default, `--apply` to commit) idempotently maps legacy stores to Version 1 without touching legacy columns.
## Marketing Kit per Product (Phase 4 / F2)

Code: `app/services/dropship_marketing_kit_service.py`, `app/api/v1/endpoints/dropshipper_marketing.py`, `app/api/v1/endpoints/public_stores.py`, `app/services/dropshipper_store_service.py`.

- **Plan gating**: Controlled by `dropshipper_plans.allow_marketing_kit` (default `true` for all plans; Launch Mode grants full access).
- **Caption templates**: Deterministic Bangla template generator (`short`, `detailed`, `offer`) using partner's selling price (falling back to suggested retail / `min_sell_price` with a visible `price_warning`), 3–5 extracted product highlights, delivery line, partner's `/s/{slug}/products/{product_slug}` UTM link (custom-domain ready via `build_store_base_url`), and remembered `dropshipper_profiles.marketing_footer` (max 300 chars). Wholesale cost and supplier fields are never exposed. Future AI hook `generate_ai_caption_hook` is disabled (`ai_generation_enabled=false`).
- **Streaming ZIP download**: `GET /api/v1/dropshipper/marketing-kit/products/{product_id}/download.zip` (rate-limited `12/minute`) spools to `tempfile.SpooledTemporaryFile` (25 MB total cap, 18 MB per-file cap), writes UTF-8 BOM `caption.txt` + clean media filenames, and falls back to `large-files-links.txt` for oversized files. Media bytes come from a contained `/media/...` path under `MEDIA_ROOT`, or from an `http(s)` URL whose host is the configured public media host (`MEDIA_PUBLIC_BASE_URL` / `S3_ENDPOINT_URL`). The fetcher resolves DNS, rejects private and metadata addresses, and re-checks every redirect hop.
- **Privacy-first tracking & attribution**: Share events and public storefront visits (`POST /api/v1/public/stores/{slug}/marketing-visit`, rate-limited `120/minute`) store zero IP/PII (`session_hash` is a truncated SHA-256 of store+product+client session key). Visits filter common bots/crawlers and dedupe for 30 minutes via Redis (with DB fallback). First-touch `utm_source`, `utm_medium`, `utm_campaign`, `utm_content` are optionally persisted on storefront `Order` rows and aggregated into partner `Most Shared` stats.

## Dropshipping notification matrix (Phase 3A)

Code: `app/services/dropship_notification_service.py`, `app/services/dropship_routing_service.py`, `app/services/telegram_notify.py`, `app/services/ws_manager.py`.

Admin Telegram alerts use `TELEGRAM_DROPSHIP_CHAT_IDS` (falling back to `TELEGRAM_CHAT_IDS`). Staff Web Push targets users with `dropshipping:read` RBAC. Staff realtime events publish to `rt:staff:dropshipping` (`dropshipping.alert`). Partner notifications use the partner's preferred language (`bn` default, `en` opt-in). Order routing alerts remain owned by `dropship_routing_service.py` and are unchanged. Retail alerts remain unchanged.

| Event / Trigger | Audience | Channels | Preference Category | Notes |
| --- | --- | --- | --- | --- |
| New storefront order (auto-forward ON & guards pass) | Implesia Admin + Partner | Admin: 1 Telegram (`DROPSHIP`, `auto-forwarded`) + Staff Push + `rt:staff:orders`; Partner: In-app + Realtime + Push | Order routing (`dropship_routing_service`) | Atomic claim via `orders.implesia_alerted_at`. |
| New storefront order (OFF / locked / guard failed) | Partner only (0 Implesia alerts) | Partner: In-app + Realtime + Push (deep link Confirm & Send) | Order routing (`dropship_routing_service`) | Excluded from Implesia new-order/packing queues. |
| Partner confirms & sends order / Offline order | Implesia Admin | 1 Telegram (`DROPSHIP`, `partner-confirmed` / `partner-offline`) + Staff Push + `rt:staff:orders` | Order routing (`dropship_routing_service`) | Atomic claim prevents duplicates. |
| Application / re-application submitted | Admin + Partner | Admin: Telegram + `dropshipping:read` Push + `rt:staff:dropshipping`; Partner: In-app + Realtime + Push | `account_security` (locked ON) | Increments `pending_applications` badge. |
| Partner approved / rejected / suspended / reactivated | Partner | In-app + Realtime + Push | `account_security` (locked ON) | Handled in `dropshipping_service`. Rejection stores `action_url="/dropshipper/apply"` and keeps the reason in the notification message. |
| Order status (`confirmed`, `packed`, `shipped`, `cancelled`) | Partner | In-app + Realtime + Push | `order_updates` (toggleable) | Retail orders unaffected; white-label guard active. |
| Order `delivered` (profit credited) | Partner | In-app + Realtime + Push + Money Email (if SMTP) | `money_payouts` (locked ON) | Single fire from `on_dropship_order_delivered`. |
| Order `returned` (RTO deducted) | Partner | In-app + Realtime + Push + Money Email (if SMTP) | `money_payouts` (locked ON) | Single fire from `on_dropship_order_returned`. |
| Wallet below negative limit | Partner | In-app + Realtime + Push + Money Email (if SMTP) | `money_payouts` (locked ON) | Fires when `available_balance < negative_wallet_limit`. |
| Partner RTO above threshold | Admin | Telegram + `dropshipping:read` Push + `rt:staff:dropshipping` | Admin alert | Default `>= 35%` over `>= 5` resolved orders; 24h cooldown (`rto_alert_last_sent_at`). |
| Payout requested | Admin + Partner | Admin: Telegram + Push + Realtime; Partner: In-app + Realtime + Push + Money Email | `money_payouts` (locked ON) | Increments `pending_payouts` badge. |
| Payout paid / rejected | Partner | In-app + Realtime + Push + Money Email (if SMTP) | `money_payouts` (locked ON) | — |
| Top-up requested | Admin | Telegram + `dropshipping:read` Push + `rt:staff:dropshipping` | Admin alert | Increments `pending_topups` badge. |
| Top-up approved / rejected | Partner | In-app + Realtime + Push + Money Email (if SMTP) | `money_payouts` (locked ON) | — |
| Plan payment submitted | Admin | Telegram + `dropshipping:read` Push + `rt:staff:dropshipping` | Admin alert | Increments `pending_plan_payments` badge. |
| Plan payment approved / rejected | Partner | In-app + Realtime + Push + Money Email (if SMTP) | `money_payouts` (locked ON) | — |
| Payout account changed | Admin + Partner | Admin: Telegram + Push + Realtime; Partner: In-app + Realtime + Push | `account_security` (locked ON) | Sets `payout_account_change_pending=true` (`pending_account_changes` badge). |
| Storefront published | Admin | Telegram + `dropshipping:read` Push + `rt:staff:dropshipping` | Admin alert | Fires on first publish (`not was_published`). |
| Incomplete storefront checkout | Partner | In-app + Realtime + Push | `incomplete_checkouts` (toggleable) | Only fires on new capture AND only if `effective.plan.allow_incomplete_recovery` is true. |

## Public dropshipping landing & safe catalog preview (Phase 5A)

Code: `app/services/dropshipping_service.py`, `app/api/v1/endpoints/dropshipper_billing.py`, `app/models/dropshipping.py`, `app/models/dropshipper_subscription.py`.

- **`GET /api/v1/public/dropshipping/catalog-preview`**: rate-limited and cached 60s in Redis. Returns only published, dropship-enabled products with a strict `PublicCatalogPreviewItem` schema (`id`, `title`, `image`, `retail_price`, `estimated_profit_min`, `estimated_profit_max`). Exact wholesale (`dropship_price`), `cost_price`, stock, and internal fields are never returned; the estimated profit range is rounded into a ±15% band so exact wholesale cost cannot be reverse-engineered.
- **`GET /api/v1/public/dropshipping/settings`**: exposes admin-configurable `approval_review_time_bn/en`, `launch_mode_enabled`, `launch_mode_note_bn/en`, `rto_charge_mode` (the mode only, not `rto_fixed_fee`), calculator example defaults, real `active_catalog_count`, and `active_partners_count` (only returned when `>= 10` approved partners, otherwise `null`).
- **Launch mode & TBD prices**: `dropshipper_plans.is_price_tbd` lets admin mark upcoming paid plans as TBD while keeping Starter free.

## Storefront dropshipping entry & apply review time (Phase 5B)

Code: `app/models/dropshipping.py`, `app/schemas/dropshipping.py`, `app/services/dropshipping_service.py`.

- `dropshipping_settings.show_home_dual_strip` (default `true`) controls whether the storefront home page displays the two-part retail/dropshipping strip below the hero. Admin updates are audited and invalidate `pub:dropshipping:settings`.
- `dropshipping_settings.approval_review_time_bn` and `approval_review_time_en` are returned in public and partner settings so the apply pending screen displays live admin-configured review expectations.

## Admin dropshipping automation & risk controls (Phase 6A)

Code: `app/services/dropship_admin_automation_service.py`, `app/api/v1/endpoints/admin_dropshipping.py`, `app/services/dropshipping_service.py`, `app/services/order_service.py`.

- **Bulk pricing rules & one-click undo**: supports `cost_plus_percent` (`cost * (1 + X%)`) and `retail_minus_percent` (`retail * (1 - Y%)`), optional `min_sell_percent_of_retail`, configurable rounding (`1/5/10/50/100`), and bulk enable/disable dropshipping for selected products or a category. Products missing `cost_price` are warned and skipped under `cost_plus_percent`. Preview and apply both require `dropshipping:write`. Every apply records previous values in `dropship_catalog_change_batches` for audited one-click undo.
- **Payout batch `.xlsx` & bulk mark-paid**: pending payouts export to `.xlsx` with separate bKash/Nagad/Rocket/Bank columns and a blank `trx_id` column. Re-uploaded `.xlsx` files validate every row in preview before confirm. Confirming runs existing `admin_mark_payout_paid` per row (ledger settlement, audit log, partner notification).
- **Advisory auto-forward eligibility**: `auto_forward_eligible` is true when `status == approved`, `not auto_forward_locked`, `delivered_count >= auto_forward_eligible_min_delivered`, and `rto_rate < auto_forward_eligible_max_rto_percent`. Auto order transfer remains the partner's own switch and is NEVER switched ON automatically.
- **Risk controls**: partner list exposes `rto_rate` and `cancel_rate`; `auto_suspend_enabled` defaults to `False` (OFF) and when enabled suspends approved partners meeting `completed >= auto_suspend_min_orders` and `rto_rate >= auto_suspend_max_rto_percent`; admin order desk flags `call_to_confirm_flag=True` on dropship orders when partner `delivered_count < new_partner_call_confirm_orders`.

## Errors contract

- Default error body: `{"error": {"code", "message", "details"}}`.
- **Admin product create (`POST /admin/products`)** returns `{"errors": [{"field", "message", "fix"}]}` with Bengali text:
  - 400 for invalid fields (every invalid field is listed),
  - 409 for conflicts (for example a duplicate slug),
  - 500 for an unexpected failure (generic message, no internals).
- Admin product update (`PATCH`) still uses the default envelope with English messages (status 422), except a taken `slug`, which returns 409 `{"errors": [{"field": "slug", ...}]}`. See TODO.md.

## Products: drafts and published

- `published` defaults to `false`. A draft needs only a `name`.
- Publishing (create or update with `published: true`) requires:
  - a price, unless the product has variants,
  - a category,
  - a main image (an uploaded image or a gallery photo).
- Every storefront query filters `published = true`. Drafts never appear in public lists, search, detail, home sections or carts/orders.
- Limits: price 0–10,000,000; quantity 0–1,000,000; at most 100 variants; at most 8 badges.
- The main image falls back to the first gallery photo, never a video.

## Product SEO and slugs

- `seo_title` (≤120), `seo_description` (≤320), `seo_keywords` (≤500, comma separated, de-duplicated) are optional; empty means the storefront falls back to the title and description.
- The slug is generated on create; on update it may be changed (format `^[a-z0-9]+(-[a-z0-9]+)*$`, ≤160, unique across products → 409 on field `slug`).
- A replaced slug is kept in `product_slug_redirects`, so `GET /products/by-slug/{old}` still returns the product (published only). A product taking a slug that is a redirect removes that redirect. Uniqueness is checked in the service; there is no DB constraint between `products.slug` and redirect slugs.
- Slug generation (new products only): Bengali letters are transliterated phonetically (`app/services/transliteration.py`; consonants carry an inherent "o" unless a vowel sign, hasanta or word end follows; Bengali digits → 0–9), then `python-slugify`. A title with nothing usable gives `product`; collisions get `-2`…`-99`, then `product-<random>`. Existing slugs are never regenerated.
- `updated_at` on public product cards and category tree nodes is the row's last change; the storefront uses it as sitemap `lastmod`.

## Uploaded media

Code: `app/services/image_storage.py`, `app/core/media_files.py`, `app/core/config.py`.

- Images are JPEG, PNG, WEBP, or GIF, checked by file signature, max 5 MB. Videos are MP4 or WEBM, checked by signature, max 50 MB. SVG, HTML, and any other type are rejected and nothing is stored.
- The stored name is a random id. The database value is always `/media/<folder>/<name>` (`products`, `banners`, `categories`, `reviews`, `about`, `sustainability`, `blogs`, `promo`, `home-media`, `footer`).
- When `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, and `MEDIA_PUBLIC_BASE_URL` are all set, the object key is `<folder>/<name>` in the bucket and `GET /media/<folder>/<name>` redirects to the public media URL. The object is stored with the matching image or video content type.
- When those five are empty, the file is written under the media root and served from disk. A partial set refuses to start.
- Deleting an owned `/media/<folder>/<name>` reference deletes that object in the bucket, or the file on disk when object storage is off. A reference outside that folder is left alone.

## Product media (gallery, video, YouTube)

Code: `app/services/image_storage.py`, `app/services/product_service.py`, `app/schemas/product.py`.

- Gallery holds at most 12 items. At most 12 uploaded images per request.
- Gallery item kinds: `image`, `video` (uploaded file), `youtube` (stored as an 11-character video id).
- Images: JPEG, PNG, WEBP or GIF, checked by file signature (magic bytes), max 5 MB.
- Videos: MP4 or WEBM, checked by extension and signature, max 50 MB each.
- YouTube: accepts a bare id or a `youtube.com` / `youtu.be` / `youtube-nocookie.com` link (`watch`, `shorts`, `embed`, `live`, `v`); anything else is rejected.
- Files use a random UUID filename under the `products` folder and are stored as in "Uploaded media" above. The saved path is `/media/products/<file>`. A replaced file always gets a new URL.
- New uploads are appended after the gallery items already in the payload, so after save the order is: existing items first, then new uploads.
- Videos and YouTube items may carry a custom `thumbnail` image (stored like a gallery photo, same type and size checks). Photos never keep one. Without it the storefront uses the YouTube still or the video's first frame.
- Thumbnail uploads use the `thumbnails` parts with `thumbnail_targets` (gallery item id, or `video:<n>` for a video uploaded in the same request). A target that is not a video/YouTube item is refused.
- Every media URL is unique (UUID filename), so a changed video, thumbnail or photo always gets a new URL and no cache can serve the old one.
- Media files owned by a product are deleted (bucket object, or disk file when object storage is off) when the product is deleted or when the file is no longer referenced after an update.

## Product badges

Code: `app/services/badge_service.py`, `app/schemas/badge.py`, `app/models/badge.py`.

- Admin-managed badges with a name (max 32 characters, unique), a slug (generated), a tone and an on/off switch (`is_active`).
- Tones: `primary`, `gold`, `dark`, `alert`, `soft`, `soft-gold`.
- A product can carry at most 8 badges, in the order chosen.
- Built-in system badges (Best Seller, New, Limited) cannot be deleted; switch them off instead.
- A badge that is on any product cannot be deleted (409); switch it off instead.
- The storefront shows only active badges.
- The legacy single `badge` field is kept in sync with the system badges for older clients.

## Delete a product

`DELETE /admin/products/{id}` (editor+):

1. Collect the product's media references.
2. Unlink its badges, delete the product and commit.
3. Delete the owned media files (from the bucket, or from disk when object storage is off).

- Past orders are kept: order items lose the product link (`ON DELETE SET NULL`) but keep their saved name and price.
- Cart lines, featured/showcase entries, badge links and variants are removed with the product (cascade).

## Bulk delete products

`DELETE /admin/products/bulk` (editor+), body `{"ids": [...]}`:

- Ids are de-duplicated. 1 to 100 ids per request.
- 422 errors: "Choose at least one product to delete" (empty), "Some product ids are not valid" (`details.invalid_ids`), "Delete at most 100 products at a time".
- Each product is deleted with the same steps as single delete and commits on its own. One failure does not stop the rest (partial success).
- Response: `requested`, `deleted`, `deleted_ids`, `skipped` (`reason: "not_found"`), `failed` (`reason: "error"`).

## Cart and orders

- Max pieces of one product (or one option) per order: the store-wide limit (Admin › Discounts, `pricing_settings.max_quantity`, default 10) or the product's custom `max_order_quantity`, which replaces it. Stock caps it further: the allowed maximum is min(limit, stock). Hard ceiling 1000 (`QUANTITY_CEILING`). The product minimum order quantity still applies.
- Over the limit, cart and order return "এই পণ্যটি এক অর্ডারে সর্বোচ্চ Nটি নেওয়া যাবে।"; the quote marks the line unavailable.
- A product with options needs an option chosen before ordering.
- Stock refusals use a generic message that never reveals the remaining count. The exposed maximum (`max_per_order`, variant/cart `max_quantity`) is min(limit, stock), so stock below the limit can be inferred from it.
- Order creation accepts an `Idempotency-Key` (8–80 letters, numbers, `_` or `-`).
- **Turnstile (public checkout only).** `POST /api/v1/orders` reads `turnstile_token` from the JSON body (optional in the schema, blank becomes missing, longer than 2048 characters is 422). The `X-Turnstile-Token` header is not read. When `TURNSTILE_SECRET_KEY` is set, a new order is placed only after `https://challenges.cloudflare.com/turnstile/v0/siteverify` returns `success: true`. The request sends the secret, the token, and `remoteip` from `CF-Connecting-IP` when that header is an IP. The timeout is 5 seconds. A missing token, a rejected token, or a siteverify failure is 400 `turnstile_failed` with message `নিরাপত্তা যাচাই ব্যর্থ হয়েছে, আবার চেষ্টা করুন`. The secret and the token are not logged. A replay of an idempotency key that already has an order returns that order and does not call siteverify. Quote, lookup, and every admin order route, including offline create, do not check a token. When the secret is empty and `ENVIRONMENT` is not `production`, the check is skipped and a debug line is logged. When `ENVIRONMENT` is `production` and the secret is empty, public checkout is refused with the same 400 and an error log that names `TURNSTILE_SECRET_KEY`. Set the secret before a production deploy.
- Order and lookup phone: Bangladesh mobile `01[3-9]XXXXXXXX`, also written as `880…` or `+880…`, with spaces, dashes, dots, brackets or Bengali digits; always stored and compared as `01XXXXXXXXX`.
- **Meta Purchase (done, not live).** A newly committed online order schedules one Conversions API `Purchase` after the commit. An offline order does not. Replaying the idempotency key, or changing status, does not send it again. The call runs in the background with a 5 second timeout and up to 3 attempts (network errors, HTTP 429, and HTTP 5xx, with a short backoff). Any failure is logged with the order number only and the shopper still gets the successful order.
- The event id is `purchase_` plus the order number (`IM-…`), returned as `analytics_event_id`. `order_number` in the response is that same number (`number` is unchanged). The browser Pixel must use this id.
- Optional request `tracking` (`fbp`, `fbc`, `event_source_url`) is not stored. A missing object, a non-object, a non-string, or a string longer than 500 characters is ignored. Unknown keys inside `tracking` are ignored.
- The payload value is the order grand total (items plus delivery, after any coupon), currency `BDT`. When the order has `coupon_code`, `custom_data.coupon` is that code. `content_ids` and `contents` use the product id. `contents[].item_price` is the line's quantity-1 selling price. `num_items` is the sum of those quantities. A line with no product id is left out (new orders always have one).
- User data sent to Meta: SHA-256 of the phone as `8801XXXXXXXXX` (spaces, dashes and `+` removed; `01XXXXXXXXX` gains `88`; anything else omits `ph`); SHA-256 of the trimmed lower-case email when there is one; SHA-256 of the first name (`fn`) and, when the name has more than one word, the last name (`ln`), lowercased with punctuation removed; SHA-256 of the district (`ct`) after trim, lowercase, and removal of punctuation and spaces; SHA-256 of country `bd`; SHA-256 of the customer id when the order has one, otherwise SHA-256 of that normalized phone (`external_id`). `client_ip_address` is not hashed: `CF-Connecting-IP`, else the first `X-Forwarded-For` entry, else the socket client host. `client_user_agent` is the `User-Agent` header, not hashed. `fbp` and `fbc` are the cookie values, not hashed. Street address, area, and notes are not sent. The access token, raw phone, email, name, IP, and user agent are not logged.
- Sending is off when `META_PIXEL_ID` or `META_CAPI_TOKEN` is empty. `META_TEST_EVENT_CODE`, when set, is included so the event shows under Meta Test events. The Graph API version is `v21.0` in code, not an environment variable.
- **Telegram (done, not live).** A newly committed order can notify every chat in `TELEGRAM_CHAT_IDS` after the commit. Replaying the idempotency key does not send again: the sender is queued only after `UPDATE orders SET telegram_notified_at = now() WHERE id = ? AND telegram_notified_at IS NULL` changes a row. That update is the claim. It runs in the request, before the HTTP task, so two workers cannot both send. The HTTP call has a 5 second timeout and up to 3 attempts (network errors, HTTP 429, and HTTP 5xx). On 429 the wait is Telegram's `retry_after` (capped at 30 seconds). Any failure is logged with the order number only. The bot token is not logged. The shopper still gets the order.
- The message is Telegram HTML. Text is escaped (`&`, `<`, `>`). It includes the order number, customer name, phone, area (not the street address), each product title with its quantity, the total, and the payment line. COD shows the amount still due (`due_amount`, or the total when that column is NULL). Bangla QR shows advance paid (`advance_amount`) and remaining (`due_amount`). When `ADMIN_BASE_URL` is set, the message links to `{ADMIN_BASE_URL}/admin/orders/{id}` — the same UUID path the admin order list uses. An empty base URL omits the link.
- Empty `TELEGRAM_BOT_TOKEN` or an empty chat list sends nothing and leaves `telegram_notified_at` NULL. Checkout is unchanged.
- **Cancel alerts** (`TELEGRAM_NOTIFY_ORDER_CANCELLED`, default off) send only when an online order's status change actually becomes `cancelled`. An offline order does not send one. The status compare-and-set already allows that once. **Low stock** (`TELEGRAM_NOTIFY_LOW_STOCK`, default off) sends when a product's on-hand `quantity` goes from above `LOW_STOCK_THRESHOLD` (5, the same cutoff as the stock report; there is no per-product reorder column) to 5 or below. A later sale that stays at or below 5 does not send again. NULL quantity (made to order) does not. The check runs on an order claim and on an inventory purchase, adjustment, or import that changes the product's quantity. Editing quantity on the product form does not. Stock put back by cancel or return does not. The alert is queued only after that transaction commits.
- Order, cancel, and low-stock alerts always use `TELEGRAM_CHAT_IDS` and `TELEGRAM_BOT_TOKEN`. They do not read `TELEGRAM_CHAT_FALLBACK_CHAT_IDS`.
- Delivery fees come from the 3 delivery zones (`inside` = Inside Dhaka, `suburban` = Dhaka Suburban covering Savar, Ashulia, Gazipur, Keraniganj, Narayanganj, `outside` = Outside Dhaka). Public checkout and partner storefront quote/order endpoints accept `delivery_zone` without requiring `district`, `area`, or `email`; when `district` is omitted/blank, the server honors `delivery_zone` (if enabled) and stores the clean default zone label (`Inside Dhaka` / `Dhaka Suburban` / `Outside Dhaka`) in `orders.district` and `""` in `orders.area` so NOT NULL columns, Steadfast booking, and invoice/label printing remain backward-compatible. Legacy callers passing a non-empty `district` continue using anti-cheating zone classification.
- Public order lookup does not expose the delivery address.
- **Status (orders desk, done, not live).** Stored values stay `new`, `confirmed`, `packed`, `shipped`, `delivered`, `cancelled`, `returned`. Rows from before `packed` existed are not rewritten. `confirmed` is the ready-to-pack queue. Allowed moves, enforced on every single and bulk change: `new` to `confirmed` or `cancelled`; `confirmed` to `packed` or `cancelled`; `packed` to `shipped` or `cancelled`; `shipped` to `delivered` or `returned`; `delivered` to `returned`. `cancelled` and `returned` are final. An illegal move is 409 `conflict` and names the allowed targets. A compare-and-set miss is 409 "This order was changed by someone else. Reload and try again."
- Cancel and return put the held stock back once. Cancel also marks the coupon redemption cancelled, so the use comes back. Return keeps the redemption. Both paths are `order_service.change_status`, including bulk.
- `delivered_at` is set the first time the status becomes `delivered`, and `returned_at` the first time it becomes `returned`. The clock is timezone-aware UTC. A later transition does not replace either value. Going to `returned` after `delivered` keeps `delivered_at` and sets `returned_at`. Admin order reads return both; public lookup does not.
- **Origin.** `orders.origin` is `online` or `offline`. It is not `orders.source` (`cart` or `direct`) and not `orders.channel`. Existing rows and checkout stay `online`. An offline order is entered by staff, stores `source = direct` and `channel = offline`, and sets `ordered_at` to the start of `order_date` in Asia/Dhaka (or now when the date is omitted). Online checkout leaves `ordered_at` NULL, so it still counts on `created_at`.
- **Offline money.** The server prices every line. An omitted `unit_price` uses the current selling price, including quantity tiers. A set `unit_price` charges that whole-taka price times quantity and still snapshots the catalog regular price and percents. `manual_discount` and `delivery_charge` are the only other client money fields, and both are validated. `total = subtotal − coupon_discount − manual_discount + shipping`, never negative, and the discount cannot exceed the merchandise. `paid_amount` is 0 through `total`. `due_amount = total − paid_amount`. Offline orders do not take a coupon. Online checkout stores `manual_discount = 0`.
- **Payments.** Checkout stays `cod` or `bangla_qr`. Offline adds `cash`, `bkash`, `nagad`, `card`, `due`. `payment_status` is `unpaid` when the collected amount is 0, `paid` when it covers the total, otherwise `partial`. Older Bangla QR rows keep `paid_amount` 0 and are read as paid `advance_amount`. Older COD stays unpaid. The migration does not write `paid_amount`.
- **Offline tracking.** Creating an offline order does not schedule Meta Purchase, the Telegram new-order message, or a cancel Telegram. There is no server GA event. A low-stock Telegram can still fire from the stock claim; that is an inventory alert. The admin client must not fire a browser Purchase or GA event when `origin` is `offline`. `analytics_event_id` stays on `OrderRead` because the field is required.
- **Call status and duplicates.** `call_status` is `not_called`, `confirmed`, `no_answer`, or `fake`. Customer history on an order is every order with the same phone: `total_orders` (including this one), `delivered`, and `returned_cancelled` (returned plus cancelled). `duplicate_warning` is true when another order with that phone has `created_at` within 24 hours of this order's `created_at`. Backdating `ordered_at` does not hide that.
- **Edits.** While status is `new` and stock is still held, `PUT /admin/orders/{id}/items` replaces the lines. The server adjusts stock by the quantity delta, recomputes totals, and keeps `coupon_discount`. A discount larger than the new merchandise, or a collected amount larger than the new total, is 422. After confirm, item edits are 422. Courier, tracking, notes, and call status can change on `PATCH` and each change is logged.
- **Activity.** `order_activities` records who did what: created, status change, call status, item edit, courier edit, print, note, and the customer-message result. Rows are inserted, never updated. `audit_events` still records `ORDER_STATUS_CHANGED`.
- **Print.** `printed_at` is the latest print. Reprint is allowed and each print is logged. Print data is a read and does not set `printed_at`.
- **Invoice id.** There is no invoice sequence and no invoice column. Print data derives `invoice_id` as `INV-` plus the eight hex characters of the order number (`IM-AB12CD34` → `INV-AB12CD34`). The same number always yields the same id. `order_number` on that payload is the order number.
- **Estimated delivery.** Print data computes a date and does not store it. The order date is `ordered_at` in Asia/Dhaka when set, otherwise `created_at` in Asia/Dhaka. Inside Dhaka and Dhaka-suburban add `DELIVERY_DAYS_INSIDE_DHAKA` (default 2). Outside Dhaka adds `DELIVERY_DAYS_OUTSIDE_DHAKA` (default 5). Both are 0–60. Changing them changes the next print, including for old orders, and does not change stored dates or totals.
- **Public tracking.** `POST /orders/lookup` is the only status lookup. The caller sends the order number or the courier tracking id, and the phone. Both pieces are required. One without the other, or both identifiers together, is 422. A wrong phone and an unknown id return the same 404. Tracking match is exact and case-insensitive. Several orders with the same tracking id and phone return the newest. The body has status, a timeline of known status times (no actor), courier, tracking, an items summary (`variant_label` plus the existing line fields), totals, and `due_amount` as the cash still due. It still has no street address. The route keeps `RATE_LIMIT_ORDER_LOOKUP` (default 30/minute) per client address.
- **Customer messages.** A real move to `confirmed` or `shipped`, on one order or in a bulk update, can queue a short Bengali message for that phone. Online and offline are both included. The status response does not wait on it and does not fail when the send fails. The same status is claimed once (`customer_sms_confirmed_at` or `customer_sms_shipped_at`, nullable, left NULL when the flag is off). A later edit does not send that status again. The result is an inserted `order_activities` row, action `customer_message`, with status, result (`logged`, `skipped`, or `failed`), and provider. No phone, message body, or token is stored there. Confirmed text has the order number, total, amount still due, and `{ADMIN_BASE_URL}/order-status?number={number}` when the base URL is set. Shipped text has the courier, the tracking id, and that link. Empty courier, tracking, or base URL drops that piece. The phone is not in the text. `CUSTOMER_SMS_ENABLED` defaults off. `CUSTOMER_SMS_ON_CONFIRMED` and `CUSTOMER_SMS_ON_SHIPPED` default on and do nothing until the master flag is on. `CUSTOMER_SMS_PROVIDER` is `log` or `noop` only. Nothing is delivered to a handset. The SSL Wireless token and sender id are not read.
- New checkout orders store `orders.channel = "website"`. Orders placed before migration 0094 stay NULL. There is no database default, so a read of an old row is NULL. `orders.source` is still `cart` or `direct` and is not the channel.
- Each new line stores `order_items.unit_cost`, a copy of `products.cost_price` at order time (NULL when the product has no cost). A later change to the product cost does not change the line. Lines placed before migration 0094 stay NULL. The value is not estimated from the current cost. It is not on any public order or product response.
- Migration 0092 fills those columns only from the earliest `audit_events` row (`ORDER_STATUS_CHANGED`, `metadata.to`) for orders that are currently delivered or returned. There is no separate status-history table. No recorded event means NULL. `orders.created_at` and `orders.updated_at` are never used as a substitute.

## Customer phone report and courier check

Code: `app/services/customer_report_service.py`, `app/services/courier/`, `app/models/courier_check.py`. Done, not live until migration 0109 is applied and `COURIER_CHECK_ENABLED` is true. Migration 0109 revises 0108 (the role seed).

- **Phone.** The query is a Bangladesh mobile, the same rule as an order: `01[3-9]XXXXXXXX`, also `880…` or `+880…`, with spaces, dashes, dots, brackets, or Bengali digits. It is stored and matched as `01XXXXXXXXX`. Anything else is 422.
- **Orders.** The report matches `orders.phone` only, online and offline. An order linked to the same account but placed with a different phone is not included. The summary counts every match. `orders` is the newest 50 by `created_at`, then id. `total_spent` is the sum of `orders.total` where status is `delivered`. Cancelled, returned, and open orders add nothing to that sum. The client cannot send a total.
- **Success rate.** `delivered / (delivered + cancelled + returned)`, rounded to 4 decimal places. Null when that denominator is 0, including a phone with only open orders. A rate of 0 (every finished order cancelled or returned) is 0, not null.
- **Customer.** `customer` is the user whose `users.phone` is that number, or null. `name` is `full_name`. `email` is null when the account has none.
- **Permission.** Both routes use the orders module read permission with `viewer_read`. A built-in viewer with orders `read_only` can view the report and refresh it. `GET /admin/orders` stays 403 for that viewer, and other protected writes stay 403. Superadmin always passes. A customer is 403. A viewer passes while that role's orders access is `read_only` or higher, and is 403 when it is `none`.
- **Courier check is off by default.** `COURIER_CHECK_ENABLED` defaults false. While it is false, `POST /admin/customers/report/courier-check` does not call a courier and does not write the cache. `GET` never calls a courier. It only reads `courier_check_results`.
- **Providers.** Steadfast, Pathao, RedX, and one generic HTTPS aggregator. A provider with its keys missing is `not_configured` and is not called. A non-https base URL or key header disables that provider the same way. One provider timing out or returning an error does not cancel the others. Each call uses its own timeout (`COURIER_CHECK_TIMEOUT_SECONDS`, default 8).
- **Steadfast is the verified adapter.** `GET {STEADFAST_BASE_URL}/fraud_check/{phone}` with headers `Api-Key` and `Secret-Key`. The body used is `total_parcels`, `total_delivered`, `total_cancelled` (or the same fields under `data`). This is the count endpoint in Steadfast's own Laravel package. The newer score endpoint, which returns ratios rather than counts, is not called. A successful Steadfast row has status `ok`.
- **Pathao, RedX, and the generic provider are unverified.** A successful call is status `unverified`, not `ok`. Pathao's published Developer API (client id, client secret, username, and password at `api-hermes.pathao.com`) has no fraud-check method, so those client credentials are not read. The adapter logs in to the merchant panel (`PATHAO_USERNAME`, `PATHAO_PASSWORD`) and posts the phone to `/api/v1/user/success`. When `show_count` is false, counts stay null. They are not stored as zero. RedX's published OpenAPI has no fraud-check method. The adapter calls the merchant customer-success URL. `REDX_PHONE` and `REDX_PASSWORD` log in when both are set; otherwise `REDX_API_TOKEN` is sent. An HTTP 400 body with the known static sample of 10 parcels and 6 delivered is an error, not a customer record. The generic provider POSTs `{"phone", "phone_number"}` to `COURIER_CHECK_GENERIC_URL`. `Authorization` sends `Bearer <key>`. Any other header name sends the key unchanged.
- **Cache.** One row per normalized phone and provider. The payload is the normalized result, not the raw courier body. Replacing a row updates it in place. The unique key is `(phone, provider)`. `checked_at` on the response is the oldest cached row among configured providers. `stale` is true when the feature's configured providers are missing a row or that oldest time is older than `COURIER_CHECK_CACHE_HOURS` (default 24). When no provider is configured, `stale` is false. A configured provider with no row is `error` / `No cached result` until a live check saves one.
- **Totals and risk.** Totals add only providers whose status is `ok` or `unverified` and whose three counts are numbers. The rate is recomputed from those sums. `risk_level` is `unknown` when that rate is null, `high` when the rate is below `COURIER_CHECK_RISK_HIGH_BELOW` (default 0.5), `medium` when it is below `COURIER_CHECK_RISK_MEDIUM_BELOW` (default 0.8), and `low` otherwise. A rate equal to a threshold stays in the better band: 0.50 is medium, 0.80 is low. These thresholds are ratios, not percents.
- **Rate limit.** The live POST is limited per staff account and per client address (`RATE_LIMIT_COURIER_CHECK`, default 10/hour). 429 uses code `rate_limited`.
- **Secrets.** Keys, tokens, passwords, and raw courier bodies are not logged and are not stored in the cache. The audit row for the POST stores the path, not the phone query.

## Bangla QR payment

- One Bangla QR image for the whole store, in `payment_settings` (slug `main`, `bangla_qr_src`). Admin uploads, replaces (old file deleted) or deletes it at `admin/site/payment`. An anonymous public `GET /site/payment` 200 uses the public catalog cache header (shared cache up to 60s). Admin payment routes stay `no-store`.
- No QR set → `bangla_qr_enabled: false`, the quote has no `bangla_qr_options`, and a `bangla_qr` order is refused with 422 "Bangla QR পেমেন্ট এখন চালু নেই। ক্যাশ অন ডেলিভারি বেছে নিন।".
- Split (server only, from the order total incl. delivery, after any coupon and after free delivery has set shipping to 0): `advance = ceil(total × percent / 100)` in whole taka, `due = total − advance` (cash on delivery). Percent must be 25, 50, 75 or 100. Example: total 1001 → 25% = 251 + 750 due. A ৳1000 order with ৳100 off and ৳70 delivery is total 970 → 25% = 243 + 727 due.
- `bangla_qr` needs a transaction ID / sender number (`payment_reference`); COD must not send a percent or reference. COD orders store advance 0, due = total. Orders placed before migration 0091 have `due_amount` NULL and read as due = total.
- The payment is not verified automatically: staff check the reference against the received payment before confirming the order.

## Prices and discounts

- Each product has a **regular price** and a **base discount %**. The quantity-1 selling price is `round(regular × (1 − base/100))`, whole taka, half up.
- **Cost price** (`products.cost_price`, numeric, null or `>= 0`) is what the shop paid. It is read and written only by the admin product API (create, update, get, list), editor or above. Public product list, detail, search, category lists, and home product cards omit it. A change is stored on the product price audit row with the old and new value.
- **Quantity tiers** give a discount % on the line total for buying more pieces in one line: the tier with the highest `min_quantity ≤ quantity` counts (a quantity with no tier of its own uses the nearest lower tier; below the first tier, or with no tiers, there is no quantity discount). Defaults: 2 → 0.25, 3 → 0.5, 4 → 0.75, 5 → 1, 6 → 1.25, 7 → 1.5, 8+ → 2.
- Line price (since 2026-11-02): `total = selling price × quantity`; `final = ceil(total − total × tier % / 100)`, always rounded **up** to whole taka; `discount = total − final`. Example: ৳700 × 2 at 0.25 % = 1396.5 → ৳1,397; × 3 at 0.75 % = 2084.25 → ৳2,085; × 4 at 1 % = ৳2,772 exactly. Worked out in integers (percent in hundredths), so an exact result is never bumped up by float error (`pricing_service.discounted_total`).
- The tier % is capped so `base + tier ≤ min(max %, 99.99 %)`; a discount never reaches 100 %. `total_discount_percent` = base + tier (capped) is a summary only. If the max % is below a product's base, the selling price is the regular price at the max % and no tier applies.
- API fields: `unit_price` = quantity-1 selling price (no longer reduced by the tier); `line_total` = the rounded-up final; `subtotal` = sum of line totals. Each line is rounded on its own (no order-level rounding).
- Store settings (`pricing_settings`, Admin › Discounts): tiers on/off, max %, tier list. Turning tiers off affects products on store-wide tiers only; products with custom tiers keep them. The max % applies to every product. No settings row = defaults (on, 90 %, default tiers).
- Per product: `tier_mode = global` (store tiers) or `custom` (its own `tiers`).
- Field mapping:

  | Concept | Column / field |
  | --- | --- |
  | Regular price | `compare_at_price` when it is above `price`, else `price` (API: `regular_price`) |
  | Quantity-1 selling price | `price` |
  | Base % | `base_discount` (hundredths, 2800 = 28 %); NULL = derived from price/compare_at (older rows). API: `base_discount_percent` |
  | Variants | always derived from the variant's price/compare_at; product tiers apply |
  | Order snapshot | `order_items.regular_price`, `base_discount`, `quantity_discount`, `total_discount` (hundredths) + `unit_price`, `line_total` |

- One function prices everything (`pricing_service.price_product`): product page block, cart, quote and order. Orders store the snapshot, so later rule or price changes never change a placed order.
- Product cards (list endpoints) show the discount from `price` and `compare_at_price`: struck-through regular price and `-X%` only when `compare_at_price > price`. Quantity tiers are never shown on cards.
- Variant products: `products.price` / `products.compare_at_price` always equal the cheapest active variant's (lowest `sort_order` on a tie; all variants when none is active). Every save re-syncs them from the variants, so `price` / `compare_at_price` sent for a variant product are ignored (the dashboard sends `compare_at_price: null` for them). Migration 0090 repaired rows saved before this rule (2026-11-03).
- Saving a product with `regular_price` (+ `base_discount_percent`) sets `price` and `compare_at_price`. Saving only `price`/`compare_at_price` keeps the saved base % when they are unchanged and clears it (derived) when they change. A base % above the max % is refused.

## Coupons

Code: `app/services/coupon_service.py`. Done, not live until migration 0096 is applied.

The shopper sends only a code. The server ignores any client discount, total, or `coupon_discount` (those fields are unknown and the request is 422). A blank code is no coupon.

- **Order of money.** Line totals already include the quantity discount. The coupon is applied after that. `subtotal` stays the sum of line totals. `coupon_discount` and `manual_discount` are taken off that subtotal, then shipping is added. `total = subtotal − coupon_discount − manual_discount + shipping`, and it is never negative. Online checkout has `manual_discount` 0, so an online total is unchanged. The discount never exceeds the eligible merchandise.
- **Percent.** Same round-up-the-payable rule as a quantity discount (`pricing_service.discounted_total`), then `max_discount` if it is set, then the eligible cap. Example: 10% of ৳1000 is ৳100. 10.5% of ৳1000 keeps ৳895 (the payable is rounded up) so the discount is ৳105. 50% of ৳1000 with `max_discount` 120 is ৳120.
- **Fixed.** Whole taka, capped by the eligible merchandise. ৳5000 off a ৳1000 line is ৳1000, and the total is the delivery charge only.
- **Free delivery.** Sets `shipping` to 0. A coupon can be free delivery only (`value` 0). Then `coupon_discount` is 0, not NULL. NULL means no coupon was used, including every order from before 0096.
- **Minimum.** `min_order_amount` is the merchandise after the quantity discount and before the coupon and before shipping. The Bangla message names that minimum in ৳ with Bengali digits.
- **Window.** `starts_at` and `ends_at` are inclusive. A clock with no timezone is Asia/Dhaka. The row stores the UTC instant. NULL start means already started. NULL end means it does not expire. Status for the admin list: inactive if `is_active` is false; otherwise scheduled if the start is in the future; otherwise expired if the end is in the past; otherwise active.
- **Limits.** `usage_limit_total` and `usage_limit_per_phone` count redemptions whose `cancelled_at` is NULL. The phone is stored as `01XXXXXXXXX`, the same normalisation as an order. On order create the coupon row is locked (`SELECT … FOR UPDATE` on PostgreSQL) and the count is taken in that transaction, so concurrent orders cannot pass the limit. SQLite tests do not take that lock.
- **First order.** The phone must have no earlier order whose status is not `cancelled`. Delivered, returned, and still-open orders all block it. A cancelled order does not, so the phone can use the coupon after a cancellation. On PostgreSQL the check also takes `pg_advisory_xact_lock(hashtext(phone))`. A coupon order and a non-coupon order for the same phone can still both commit if they race; two uses of the same coupon cannot.
- **Restrictions.** Empty product and category lists mean the whole cart. Otherwise the discount covers only lines whose product is listed or whose category is listed or is a descendant of a listed category. No such line is `coupon_not_eligible`.
- **Quote.** Optional `coupon_code`. Optional `phone`: when it normalises, the per-phone limit and the first-order rule are checked. When it is omitted, those two are checked only at order create. An invalid code does not fail the quote. `coupon` is null when no code was sent, or `{ code, valid, discount, free_delivery, error_code, message }`.
- **Create.** The code is re-checked after stock is claimed and before the order row is inserted. A failure raises 422 and the stock claim rolls back. The order stores `coupon_code` and `coupon_discount`. The redemption is inserted in the same transaction.
- **Cancel and return.** Cancel (the status change in `order_service.change_status`, including a bulk move) sets the redemption `status` to `cancelled` and sets `cancelled_at`. The use comes back. A return does not. The discount was already given, `delivered_at` stays, and the sale stays on the delivery day, so the redemption stays counted. There is no delete of a coupon that has ever been redeemed; turn `is_active` off. This API does not offer delete at all.

Customer-facing codes and messages:

| `error.code` | Message |
| --- | --- |
| `coupon_not_found` | এই কুপন কোডটি পাওয়া যায়নি। বানানটা আবার দেখুন। |
| `coupon_inactive` | এই কুপনটি এখন বন্ধ আছে। |
| `coupon_not_started` | এই কুপনটি এখনো চালু হয়নি। |
| `coupon_expired` | এই কুপনের মেয়াদ শেষ হয়ে গেছে। |
| `coupon_min_amount` | এই কুপনটি কমপক্ষে ৳{minimum}-এর অর্ডারে ব্যবহার করা যাবে। |
| `coupon_usage_limit` | এই কুপনটি ব্যবহারের সর্বোচ্চ সীমায় পৌঁছে গেছে। |
| `coupon_phone_limit` | এই মোবাইল নম্বরে এই কুপনটি আর ব্যবহার করা যাবে না। |
| `coupon_first_order_only` | এই কুপনটি শুধু আপনার প্রথম অর্ডারে ব্যবহার করা যাবে। |
| `coupon_not_eligible` | আপনার কার্টে এই কুপনের জন্য কোনো পণ্য নেই। |

On a quote those fields are `coupon.error_code` and `coupon.message`. On order create they are `error.code` and `error.message` in the usual envelope, status 422.

## Inventory ledger

Code: `app/services/inventory_service.py`, `app/services/inventory_excel.py`, `app/models/inventory.py`.

On-hand stock stays on `products.quantity` or, when the product has options, on `product_variants.quantity`. The ledger records every change. It does not replace those columns.

- **Suppliers** have a name, phone, address, and note. Phone is stored as typed (it is not forced into the shopper `01…` format).
- **Purchases** are insert-only. One purchase has a supplier, a date, and an invoice number. Each line is a product, or a variant when that product tracks stock per option, plus a quantity and a unit cost. Saving a purchase adds the quantity to that stock bucket and writes a `purchase` movement in the same transaction.
- **Weighted average cost** updates `products.cost_price` (and `product_variants.cost_price` when `variant_id` is set) when a purchase is saved. The previous count is the bucket being received: the product quantity, or that variant's quantity. Other variants are not part of the average. `cost_price` on the product and on the variant are each updated independently using the same weighted-average formula:
  - No previous `cost_price`, or previous stock is NULL or `<= 0`: the new cost is the incoming unit cost.
  - Otherwise `(old stock × old cost + incoming qty × incoming unit cost) ÷ (old stock + incoming qty)`.
  - Both costs are rounded half up to 2 decimal places before the division, and the result is rounded half up to 2 decimal places. Example: 1 on hand at 1.00 plus 1 at 1.01 → 1.005 → 1.01.
  - A NULL quantity (made to order) is not turned into a number. The purchase is still recorded and the cost becomes the incoming unit cost.
  - The product row is locked (`SELECT … FOR UPDATE`) before the count and the cost are read, so a second purchase waits and then weighs against the updated figures.
- **Stock movements** are insert-only. There is no update or delete endpoint. The service refuses an ORM update or delete. On PostgreSQL a trigger rejects DELETE and any change to the quantity, type, cost, note, or time. Deleting a product, variant, order, purchase, import batch, or user may only null that foreign key; the movement row stays. A correction is a new movement. `quantity` is signed: sale is negative; purchase, opening, cancel, and return are positive; an adjustment is the difference. A cost-only import uses 0 and does not change the count.
- **Orders.** When `_claim` actually decreases a count, it stages a `sale` movement. The row is inserted in that same transaction after the order id exists, before commit. A failed order rolls the stock change and the movement back together. `_restore` writes `cancel` when the new status is `cancelled` and `return` when it is `returned`, and only when the count was a number (the same rows the stock update touches). Delivered does not put stock back. A second cancel does not write a second movement. Unlimited stock (quantity NULL) does not write a sale or a reversal, because the count does not change.
- **Adjustments** (damaged, lost, count correction) need a reason. Editor or above. The count cannot go below zero. A product or variant with no count (NULL) is refused.
- **Opening stock** (`POST /admin/inventory/opening-stock` or `python -m scripts.opening_stock`) writes one `opening` movement per product, or per variant when stock is per option, using the current count. It does not change the count. Made-to-order rows are skipped. Running it again adds nothing. A partial unique index blocks a second opening for the same product or variant.
- **Excel (.xlsx).** Exports: products and stock, purchases, movements, each filterable by date. Imports: purchases, opening stock, stock count, and cost price. Each import type has a blank template. Import is two steps: a preview lists every row as valid or names what is wrong; confirm then saves the valid rows in one transaction. Invalid rows are not saved. Products are matched by `product_id`, `variant_id`, or `sku` only, never by name. Imports add movements or purchases; they do not overwrite old ones. A stock count becomes an adjustment for the difference between the counted quantity and the current count (zero difference saves nothing). An opening-stock row must equal the current count. The same file (SHA-256 of the bytes) imported again is refused until `confirm_duplicate` is sent. Files must be `.xlsx`, at most 2 MB and 2,000 data rows. Exports stop at 20,000 rows.
- Cost and unit cost are admin-only. They are not on any public or storefront response.

## Sales reports

Code: `app/services/report_service.py`, `app/services/shop_sql.py`. The dashboard overview (`dashboard_service.overview`) uses the same SQL style.

Dates are inclusive Asia/Dhaka calendar days. The window is half-open: from 00:00 on `from` through 00:00 on the day after `to`. Presets: `today`, `7d` (last 7 inclusive days ending today), `this_week` (Monday through today), `this_month` (the 1st through today), `last_month` (the whole previous calendar month), `this_year` (Jan 1 through today). A preset and a from/to pair cannot be used together. `from` after `to` is refused. The longest range is 366 days. Optional `product_id`, `category_id` (that category and its descendants), `supplier_id`, `channel`, `origin` (`online` / `offline`), and `profit_filter` (`all` / `profit` / `loss` / `unknown_cost`) narrow reports. A channel filter does not match an order whose channel is NULL, including old orders and `channel=website`.

Every total is a SQL aggregate. Python only turns those totals into a ratio (margin, return rate, net sales) and fills empty chart days. Order rows are not loaded.

- **Sales** count an order on `delivered_at`, not on `created_at`. Returned orders (`status = 'returned'`) are excluded from realized sales, units sold, shipping, COGS, profit, product sales, trend, and 30-day no-sale checks, while `delivery_report` and `product_report` continue reporting returned counts and return value separately.
  - Order count: realized delivered orders (`status != 'returned'`) in the window.
  - Units sold: sum of line quantities on those orders.
  - Gross sales: sum of `coalesce(regular_price, unit_price) × quantity`.
  - Discount: gross minus the sum of `line_total` (the list-price discount and the quantity discount), plus the coupon share and the staff `manual_discount` share. When `regular_price` is NULL, only the quantity discount and those order discounts remain. `coupon_discount` on the response is the coupon share only and `manual_discount` is the staff manual-discount share only (both are included inside `discount`). A NULL `orders.coupon_discount` counts as 0. `manual_discount` is 0 on every order from before the orders desk, so those reports do not move.
  - Delivery charge: sum of `orders.shipping`, once per realized delivered order. A product or category filter still counts the whole order's delivery charge, not a share of it. Free delivery is already shipping 0; it is not added again as a discount.
  - Net sales: merchandise (`line_total`) plus delivery minus the coupon share and the `manual_discount` share, which is gross minus discount plus delivery. With no product, category, or channel filter this equals the sum of `orders.total` across realized delivered orders.
  - A product or category filter keeps that filter's share of the coupon and of `manual_discount`: `round(discount × matching line_total ÷ order merchandise)`, half up, per order. The product report rounds per line instead, so a filtered product total can differ from the sales total by a taka.
- **Profit** uses only realized delivered lines (`status != 'returned'`) that have `unit_cost`. Revenue is the sum of those lines' `line_total` minus that line's share of the coupon and of `manual_discount`. Delivery is not included. Cost is `quantity × unit_cost` (where `unit_cost` snapshots `variant.cost_price` if set on the variant, else `product.cost_price`). Profit is revenue minus cost. `loss_amount` is the SQL sum of absolute negative margins across realized known-cost lines sold below cost (`net_line_revenue < quantity × unit_cost`). Margin is profit ÷ that revenue × 100, half up to 2 decimals, and NULL when that revenue is 0. A line with no `unit_cost` is counted separately (`unknown_cost_lines`, `unknown_cost_units`, `unknown_cost_revenue`) and is not treated as zero cost. Its revenue is also net of its discount share. Profit and margin are NULL when every line in the window has an unknown cost.
- **Profit & Loss (`GET /admin/reports/profit-loss`)** combines realized sales waterfall (`gross_sales`, `product_discount`, `coupon_discount`, `manual_discount`, `delivery_charge`, `net_realized_sales`), `returned_order_value`, COGS (`total_cost`), `gross_profit`, `loss_amount`, `net_profit`, `margin_percent`, unknown-cost totals, and collections (`collected_amount` + `due_amount` across realized delivered orders). Collected taka uses `paid_amount` when `> 0`, full `total` for settled delivered `cod` orders with `paid_amount = 0`, or `advance_amount` for legacy `bangla_qr` orders with `paid_amount = 0` (capped at `total`), and `due_amount = max(total - collected, 0)`.
- **Products (`GET /admin/reports/products`)** list one row per product: `slug`, `sku`, `category_name`, `supplier_id`, `supplier_name`, `units_sold`, `avg_selling_price`, `unit_cost_avg`, `current_cost_price`, `current_stock`, `stock_value`, `revenue` (`line_total` minus that line's coupon and `manual_discount` share), `cost`, `profit`, `is_loss` (`profit < 0`), `margin_percent`, `return_count`, `returned_units`, `return_value`, and `unknown_cost_units`. Supports SQL-level `profit_filter` (`profit` / `loss` / `unknown_cost`) and `sort` (`revenue`, `profit`, `margin`, `units_sold`, `cost`, `stock_value`). Units, revenue, and cost count only realized delivered orders (`status != 'returned'`) whose `delivered_at` is in the window.
- **Channel & Payment Breakdown (`GET /admin/reports/channels`)** splits realized delivered orders, units, net sales, COGS, profit, margin %, collected, and due by `origin` (`online` vs `offline`) and by `payment_method` (`cod`, `bangla_qr`, `cash`, `bkash`, `nagad`, `card`, `due`).
- **Supplier Performance (`GET /admin/reports/suppliers`)** aggregates per supplier: `linked_products_count`, `purchase_count`, `total_purchased_units`, `total_purchase_spend` (by `Purchase.purchased_on` inside the Dhaka date window), realized `units_sold`, `sales_revenue`, `cogs`, `net_profit`, `margin_percent`, `current_stock_units`, and `current_stock_value`.
- **Single Product Performance Analytics (`GET /admin/products/{product_id}/analytics`)** returns current stock/retail valuation, lifetime and last-30-Dhaka-days sales/COGS/profit/loss/margin/returns aggregates, and the 20 latest `StockMovement` entries for the Admin Product View page.
- **Offline orders business-date alignment, customer linking & payments:** `POST /admin/orders/offline` accepts optional `initial_status` (`new`, `confirmed`, `delivered`) and `mark_delivered: bool`. When created as `delivered`, `delivered_at` is set to `ordered_at` (the chosen business date, or now when omitted); when an offline order with `ordered_at` transitions to `delivered` later, `delivered_at` also defaults to `ordered_at` (when still NULL) so backdated counter sales land on their exact business date in all reports. Offline order creation also links `Order.user_id` automatically when a registered customer matches `phone`. Due/partial payments can be collected incrementally via `POST /admin/orders/{id}/payments` (rejecting cancelled/returned orders or overpayment) or set directly via `PATCH /admin/orders/{id}` (`paid_amount`), always recomputing `due_amount = total - paid_amount` and writing a `payment_updated` activity row.
- **Optional product supplier:** `products.supplier_id` (nullable FK to `suppliers.id ON DELETE SET NULL`) is admin-only (never exposed on public storefront endpoints), validated as non-deleted on create/update, clearable with `null`, and filterable via `GET /admin/products?supplier_id=...`.
- **Admin-Only Safe Deletion & Reconciliation (`RequireSuperadmin`):** Only `superadmin` may inspect delete-impact or delete Orders, Badges, and Suppliers (`editor` and `viewer` receive 403).
  - **Orders (`GET /admin/orders/{id}/delete-impact`, `DELETE /admin/orders/{id}`):** Requires `confirm: true` and `reason` (≥ 3 chars). In one atomic transaction, if `inventory_held` and `reconcile_stock` are both true, locks products/variants, restores on-hand stock, and inserts positive `adjustment` movements (`order_id=NULL`, note referencing `#order_number` and `reason`) so `sum(stock_movements.quantity) == on_hand`; records a complete `ORDER_DELETED` snapshot in `audit_events`; removes order items/activities/idempotency/coupon redemptions; and nulls `order_id` on preserved historical movements, reviews, and notifications.
  - **Badges (`GET /admin/badges/{id}/delete-impact`, `DELETE /admin/badges/{id}`):** Refuses built-in (`is_system=True`) badges with 409. Supports `mode="unlink"` (removes links) or `mode="merge"` (moves links to `target_badge_id`, skipping duplicates on products that already have the target), recomputes legacy `products.badge`, logs `BADGE_DELETED`, and deletes atomically.
  - **Suppliers (`GET /admin/inventory/suppliers/{id}/delete-impact`, `DELETE /admin/inventory/suppliers/{id}`):** Supports `mode="merge"` (moves all purchases & linked products to `target_supplier_id`, logs `SUPPLIER_MERGED`, hard-deletes old row), `mode="archive"` (default; soft-deletes while keeping purchase history intact and optionally clearing `products.supplier_id`), and `mode="hard_delete"` (permitted only when `purchases_count == 0`, else 409; clears `products.supplier_id`, logs `SUPPLIER_DELETED`, deletes row).
- **Stock** is the stock right now. The date filter does not limit it, and channel is ignored. Stock value is `quantity × cost_price` where both are set, `potential_retail_value` is `quantity × price` where `quantity` is set, and `expected_profit_on_hand` is `quantity × (price - cost_price)` where both are set. Units with no cost are `unknown_cost_units` and products missing `cost_price` are counted in `missing_cost_count`. Low stock is `quantity` not NULL and `quantity ≤ 5` (zero counts; a NULL quantity, made to order, does not). "No sale in 30 days" means no line of that product on an order whose `delivered_at` falls in the 30 Dhaka days ending today (today and the 29 days before it).
- **Movements** sum `stock_movements.quantity` (sale is negative). Opening balance is the sum of movements before the window. The period totals are opening, purchase, sale, return, cancel, and adjustment. Closing stock is the sum of every movement before the end of the window, so closing = opening balance + those six totals. Channel is ignored.
- **Delivery and returns.** Delivered counts `delivered_at`. Returned counts `returned_at`. Cancelled counts `updated_at` while `status` is `cancelled`, because there is no `cancelled_at`. A later edit of a cancelled order (courier, tracking) can move `updated_at` and therefore the cancel day. Return rate is returned ÷ delivered × 100, NULL when nothing was delivered. It can be over 100% when more orders were returned in the window than delivered in it. An order delivered and returned in the same window counts in both.
- **Trend** is net sales and profit by day, week, or month. Net sales subtract that day's coupon share. Profit uses known-cost revenue after the same share. Week buckets start on Monday. Month buckets start on the 1st. The first and last bucket can be partial. The default grain is day up to 31 days, week up to 92, otherwise month. An empty day has profit 0. A day whose only sales have no `unit_cost` has profit NULL.
- **Coupons** (`GET /admin/reports/coupons`) count active redemptions whose `created_at` (the order time, not `delivered_at`) is in the window. Cancelled redemptions are omitted. A returned order stays. Per coupon: times used, total discount (sum of `discount_amount`), total sales (sum of `orders.total`, which is after the coupon and includes delivery). The date query is the shared one (preset or from/to, 366 days, Asia/Dhaka). Product, category, and channel are ignored. This report will not match the sales report for orders that are not yet delivered. The Excel export follows the other report workbooks.

The dashboard still counts revenue, orders, customers, pending, statuses, best sellers, areas, categories, and the chart by `created_at`, and it still leaves cancelled and returned orders out of revenue. Its delivered count is the number of orders whose `delivered_at` is in the window, including one that was later returned.

## Public catalog cache

Code: `app/core/public_edge_cache.py`, `app/middleware.py`.

- `no-store` is set per route by `no_store` in `app/api/deps.py`, not by a global default.
- An allowlisted public catalog/storefront `GET` returns `Cache-Control: public, max-age=0, s-maxage=60, stale-while-revalidate=300` only for HTTP 200 with no `Authorization` header, no API-key header, no `Cookie`, and no `Set-Cookie`. Any other case on those paths is `no-store`.
- `/auth`, `/cart`, `/orders`, `/admin`, `/dropshipper`, `/customer`, checkout, mutating methods, and non-200 responses stay `no-store`.
- Public store visibility JSON stays `private, no-store`. `/api/v1/dropshipper/*` stays private.

## Categories

- Categories form a tree with a maximum depth (`MAX_DEPTH`) and a database cycle guard.
- At most 1000 categories.
- A listing filtered by a hidden or missing category returns an empty list instead of leaking hidden products.

## Storefront SEO

Code: `app/services/site_settings_service.py`, `app/schemas/site_settings.py`.

- One `site_settings` row (slug `main`) holds the home/default document title, the default meta description, an optional title template, and optional homepage H1 copy in Bangla and English. There is no second settings table for this.
- Lengths, counted in characters: `seo_title` ≤ 70, `seo_description` ≤ 170, `seo_title_template` ≤ 80, `seo_h1_bn` ≤ 160, `seo_h1_en` ≤ 160. A template that is set contains `%s` exactly once and no other `%` (`%s | Implesia Mart`). The storefront replaces `%s` with that page's title.
- Empty is stored and returned as `null`. The storefront then keeps its built-in copy. Homepage `<title>` uses `seo_title`. Homepage H1 uses `seo_h1_bn` and `seo_h1_en`. The API does not invent a fallback title or H1.
- PATCH leaves out a field to keep it. `null` or a blank string clears it. Whitespace collapses to one space.
- Public `GET /api/v1/site/settings` uses the public catalog cache header on an anonymous 200 (`Cache-Control: public, max-age=0, s-maxage=60, stale-while-revalidate=300`). The handler still reads the database (Redis may serve the JSON for 60s). Admin GET and PATCH are `Cache-Control: no-store`. Editor or above. A viewer is 403.

## CMS content

- Home sections (hero, categories, featured, showcase, promo, …), about, sustainability, shipping, privacy, FAQs, contact, blogs, site header/footer/contact, and the storefront SEO settings are admin-edited and read publicly.
- Admin href fields reject script schemes (`javascript:` and similar).
- Home showcase rows (`gadgets` = Trending, `fashion`) are curated lists: admin `choices` and added/edited items must be published products from any category (422 "Choose a published product"; an edit may keep its current product if it was hidden later). At most 12 per row, no duplicates. Public `GET /home/showcase` returns only published pinned products.
- Home media section (`home_media`, one row, `app/services/home/media_service.py`): `media_type` is `image`, `video` or `youtube`. Public `GET /home/media` returns null unless active with a heading and usable media (image needs `image_src` + `media_alt`, video needs an MP4/WEBM `video_src`, YouTube needs the id). `youtube_url` accepts watch / youtu.be / shorts / embed links or an id (same `youtube_id()` check as products) and is stored as the id. The button is shown only when `cta_enabled` with a label and a link that is a site path (`/…`, no `//` or `..`) or `https://`. On save only the chosen type's fields are kept (image: no video/YouTube/thumbnail; video: no image/YouTube; YouTube: no image/video) and replaced or dropped files under `/media/home-media/` are deleted. Uploads: images 5 MB (JPEG/PNG/WEBP/GIF by content), videos 50 MB (MP4/WEBM by content). An anonymous public 200 uses the public catalog cache header. Admin responses stay `Cache-Control: no-store`.
- Blog and CMS writes name every invalid field in 422/409 errors.

## Language preference

Code: `app/models/user.py`, `app/services/user_service.py`, `app/services/notification_service.py`.

- Each user has two nullable preferences: `preferred_language` (customer dashboard, dropshipper portal, and customer-facing notifications) and `admin_preferred_language` (admin dashboard). Allowed values are `bn` and `en`. `NULL` is not a language; the client applies the surface default (Bangla for portal surfaces, English for admin).
- A user reads and updates only their own row, via `/api/v1/auth/preferences` or `/api/v1/customer/preferences`. The choice is stored on the user, so it survives logout and is available on another device after login.
- Before login the client may keep the last choice in a cookie. After login it applies the saved column for that surface.
- In-app notifications for customers and dropshippers are written in `preferred_language`, or Bangla when that column is null. The language is stored on `customer_notifications.language` (already present; not a new column). An admin status update may still send `notification_language` `bn` or `en` to override that one notification. Omitting it uses the recipient's saved language.
- Partner and customer errors that the UI must translate return a stable `error.code`. The frontend dictionary owns the wording. The API `message` stays English so older clients keep working.
- Later UI copy is added only in the frontend dictionaries (`implesia-mart`). Do not add a second language column or a second preference endpoint.

## Customer dashboard, notifications & purchased history

Code: `app/services/customer_auth_service.py`, `app/services/customer_purchased_service.py`, `app/services/notification_service.py`, `app/services/review_service.py`.

- **Profile & avatar:** `PATCH /customer/profile` keeps omitted fields as stored and clears optional `email`, `district`, `area`, and `address` to `NULL` when explicitly sent as `null` or blank string. `POST /customer/profile/avatar` stores under `/media/avatars/` and deletes any replaced owned avatar. `DELETE /customer/profile/avatar` clears `avatar_url` to `NULL` and deletes the owned file.
- **Dashboard summary:** `total_orders` counts all orders owned by the customer; `active_orders` counts `new`, `confirmed`, `packed`, `shipped`; `delivered_orders` counts `delivered`; `cancelled_orders` counts `cancelled`; `total_spent` sums `orders.total` and `total_products_purchased` sums `order_items.quantity` across non-cancelled/non-returned orders; `unread_notifications` counts unread notifications within the last 30 days.
- **In-app notifications & 30-day retention:** Notifications are created automatically when a new online order is placed (for logged-in or phone-matched customers; never duplicated on idempotency replays), when admin changes status via single `PATCH` or `POST /bulk-status` (unless `notify_customer` is false). Rows older than 30 days are physically purged opportunistically on notification list/create (global cleanup throttled per hour plus immediate per-user cleanup on list) and via standalone `notification_service.purge_expired_notifications(db)`. Customers may also delete individual own notifications (`DELETE /customer/notifications/{id}`).
- **Customer order tracking:** Step timestamps come from `order.created_at` (`new`), `order_activities` (`status_changed`), and `order.delivered_at`/`order.returned_at` fallbacks — never fabricated from `order.updated_at`. Terminal statuses `cancelled` and `returned` show the reached forward steps followed by a completed terminal step. `tracking_url` and `live_events` default to `null` and `[]` for future live courier API integration.
- **Purchased products history:** Returns all line items from eligible orders (`confirmed`, `packed`, `shipped`, `delivered`) newest first without deduplicating repeat purchases across orders. Includes `quantity`, `line_total`, `order_status`, `paid_amount`, `due_amount`, and `payment_status` (`paid` when paid ≥ total, `partial` when 0 < paid < total, `cod_due` when unpaid COD, else `unpaid`). `can_review` is true per product until the customer submits one verified review for that product.

## Direct Communication Engine (Phase 19)

Code: `app/models/communication.py`, `app/services/communication_service.py`, `app/api/v1/endpoints/customer_communication.py`, `app/api/v1/endpoints/admin_communication.py`. Schema is migration `0110` (`down_revision` `0109`). `0108` is the role seed, not this schema. The earlier "Next Migration `0108`" note in `docs/HANDOFF.md` referred to these tables.

- **Seller-ready thread types & statuses:** Every `conversations` row has `type` in `('customer_support', 'seller_support', 'customer_seller')` and `status` in `('open', 'pending', 'resolved', 'closed')`, with optional `customer_id`, `seller_id`, `order_id`, `product_id`, and `assigned_staff_id`.
- **Dynamic RBAC (`communication` module):** `superadmin` has `full`, `editor` defaults to `read_write`, `viewer` defaults to `read_only`, `customer` has `none`, and Superadmin can grant `communication` permissions to any custom staff role.
- **Participant & internal note isolation:**
  - Customers only access conversations where `customer_id == user.id` (404 otherwise).
  - Staff internal notes (`is_internal_note=true`) are visible ONLY to staff with `communication:read`, NEVER returned to customers, NEVER overwrite `conversations.last_message_preview`, NEVER increment customer unread counts, and NEVER broadcast to `rt:user:{customer_id}` or non-admin WebSocket connections subscribed to `rt:conv:{id}`.
  - Starting a customer support thread (`POST /customer/conversations`) reuses an existing `open`/`pending` `customer_support` conversation matching the same `(order_id, product_id)` context.
- **Scale & anti-spam invariants:**
  - Message history uses O(1) keyset/cursor pagination (`before_created_at`, `before_id`, `limit <= 50`) backed by `(conversation_id, created_at DESC, id DESC)`.
  - Conversation unread counts and admin inbox summaries run via single aggregated SQL queries (zero N+1).
  - Sending messages enforces a Redis sliding-window rate limit of `20 messages / 10 seconds` per user (429), sanitizes control characters, validates 1–2000 character length (unless an image attachment under `/media/chat/` is supplied), and publishes `message.created` via `realtime_hub` after commit.
  - When staff replies publicly to an offline customer (verified via Redis presence `presence:user:{id}`), an in-app `CustomerNotification` (`type="support_message"`) is created at most once per conversation per 5 minutes (`chat:notify:{conv_id}:{user_id}`).
- **Unanswered-chat Telegram fallback.** When `TELEGRAM_CHAT_FALLBACK_ENABLED` is true, a customer message with no staff reply after `TELEGRAM_CHAT_FALLBACK_DELAY_SECONDS` sends one Telegram alert. The destination is every chat in `TELEGRAM_CHAT_FALLBACK_CHAT_IDS` when that list is set and non-empty. When the list is empty or unset, the alert uses `TELEGRAM_CHAT_IDS`. The bot token is `TELEGRAM_BOT_TOKEN`, the same token as order alerts. Order, cancel, and low-stock alerts stay on `TELEGRAM_CHAT_IDS`.

## Partner storefronts: publish readiness, slug history & preview (Step 1)

Code: `app/models/dropshipper_store.py`, `app/services/dropshipper_store_service.py`, `app/api/v1/endpoints/dropshipper_store.py`, `app/api/v1/endpoints/public_stores.py`, `app/api/v1/endpoints/admin_dropshipping.py`. Schema: migration `0124` (`down_revision = "0123"`).

- **Public visibility invariant:** A public storefront (`/api/v1/public/stores/{slug}` and all sub-routes including `incomplete-checkout`) is visible ONLY when `dropshipper_stores.slug == slug` AND `is_published == true` AND `dropshipper_profiles.status == 'approved'`. Draft, pending, rejected, and suspended stores always return `404`.
- **Visibility reads are not shared-cacheable:** `GET /api/v1/public/stores/{slug}`, `GET /{slug}/routing`, `GET /{slug}/products`, `GET /{slug}/products/{product_slug}`, and `GET /{slug}/lp/{product_slug}` respond with `Cache-Control: private, no-store`, `CDN-Cache-Control: no-store`, and `Cloudflare-CDN-Cache-Control: no-store` on both `200` and `404`. A shared cache must not reuse a published `200` after unpublish. `PublicDbSession` reads the primary database (statement timeout only; not a replica). There is no Redis or in-process cache of the store JSON. Unpublish commits `is_published=false` before enqueueing the `store:<slug>` edge tag. The HTML edge cache (frontend `revalidate` + that tag) remains the scale layer. `GET /sitemap-slugs` (`max-age=300`) and `GET /resolve-host` (`max-age=60`) stay separately cacheable.
- **Single source of truth for slug & 301 history:** `dropshipper_stores.slug` is the only public URL slug (never `dropshipper_profiles.shop_slug`). Bangla and non-ASCII shop names are transliterated to lowercase ASCII (`a-z`, `0-9`, `-`, 3–80 chars, no reserved route words, fallback `shop-<hex>`). Changing a store slug inserts the previous slug into `dropshipper_store_slug_redirects` and records `DROPSHIPPER_STORE_SLUG_CHANGED`. Hitting an old slug on public GET routes returns HTTP `301` (`Location` + `X-Store-Redirect-Slug`) when the target store is live and approved, or `404` otherwise. Historical slugs cannot be claimed by another partner.
- **Explicit publish/unpublish & readiness check:** `POST /api/v1/dropshipper/store/publish` (and `PATCH /store` when enabling `is_published`) checks readiness and blocks with `422` + stable `error.code` + bilingual (`bn`/`en`) reason if: partner is suspended (`partner_suspended`), not approved (`partner_not_approved`), paid plan is expired/on hold (`plan_hold`), 0 active store products (`no_products`), or missing shop name/phone (`shop_name_missing`, `shop_phone_missing`). Publishing sets `published_at` and writes `DROPSHIPPER_STORE_PUBLISHED` to `audit_events`. Unpublishing (`POST /unpublish`) sets `is_published=false`, clears `published_at`, and writes `DROPSHIPPER_STORE_UNPUBLISHED`.
- **Owner-only draft preview:** `GET /api/v1/dropshipper/store/preview*` serves scrubbed storefront/product payloads strictly to the authenticated store owner even while `is_published=false`, with `Cache-Control: no-store`.
- **Read-only admin diagnostic:** `GET /api/v1/admin/dropshipping/store-diagnostic` (`dropshipping:read`) inspects `slug` or `profile_id` with zero writes and reports store existence, `store.slug`, `is_published`, `published_at`, `profile.status`, `profile.shop_slug`, slug mismatch, and failing visibility conditions.

## Partner storefront checkout, white-label isolation & public dropshipping settings (Phase 0A-2)

Code: `app/api/v1/endpoints/public_stores.py`, `app/services/turnstile.py`, `app/services/dropshipper_store_service.py`, `app/services/notification_service.py`, `app/services/customer_notify.py`, `app/api/v1/endpoints/dropshipper_billing.py`, `app/services/dropshipping_service.py`.

- **Turnstile on partner storefront & landing-funnel orders:** `POST /api/v1/public/stores/{slug}/orders` enforces `turnstile.verify_checkout(request, payload.turnstile_token)` using the shared `TURNSTILE_SECRET_KEY`. In `production`, an unset secret or missing/invalid token fails closed with HTTP 400 (`error.code = "turnstile_failed"`). Replays of an existing `Idempotency-Key` for the same store owner return the recorded order before Turnstile verification so network retries do not consume a fresh single-use token. Storefront quote (`POST /orders/quote`), read endpoints, partner portal orders, and admin orders do not require Turnstile.
- **White-label customer notification isolation:** `notification_service.create_order_status_notification` immediately returns `None` when `order.dropshipper_id is not None`. Dropship customers never receive Implesia in-app notifications, WebSocket events, or Web Push even if their phone number matches an Implesia customer account.
- **White-label customer SMS & status links:** `customer_notify` formats confirmed/shipped SMS for dropship orders with the partner's shop name (`white_label_shop_name` / `DropshipperProfile.shop_name`) and links to `{ADMIN_BASE_URL}/s/{store_slug}/order-status?number={order_number}`. It never mentions `"Implesia"` and never falls back to Implesia's `/order-status` URL (if no store slug exists, the link is omitted). Retail orders (`dropshipper_id IS NULL`) remain unchanged.
- **Public dropshipping settings:** `GET /api/v1/public/dropshipping/settings` returns only safe program terms (`enabled`, `registration_fee`, `payout_unlock_days`, `min_withdrawal_amount`, `require_cod_reconciled`, `payout_methods`), cached 60s in Redis (`pub:dropshipping:settings`) and invalidated immediately on admin settings updates. Internal risk and fee settings (`negative_wallet_limit`, `rto_fixed_fee`, `platform_fee_percent`, etc.) are never exposed.

## Soft NID image check (browser OCR)

Code: `app/schemas/dropshipping.py` (`NidCheckDetails`), `app/services/dropshipping_service.py`. Schema is additive migration `0153` (`down_revision = "0152"`). Do not apply it until a verified backup is approved.

- **Browser OCR only:** The API does not run Tesseract. The storefront may send the result of a Tesseract.js (`eng+ben`) pass. Admin approval stays the decision. A failed or missing OCR result never rejects the application.
- **What is stored:** New `POST /api/v1/dropshipper/apply` submissions write `nid_check_status`. `passed` is kept only when `nid_check_details` is present, `keyword_match` and `number_match` are both true, and one of `extracted_numbers` is the typed NID (digits only; spaces and dashes ignored). Any other case, including a client that claims `passed` without that evidence, is stored as `needs_review`. Omitting both fields stores `needs_review` with null details. Rows created before the column existed stay null (no backfill).
- **Who can see it:** `nid_check_status` and `nid_check_details` are on the admin partner detail and the admin partner list. Applicant responses (`POST /apply`, `GET /dropshipper/me`) do not include them.
- **Typed NID:** A non-blank NID must be 10, 13, or 17 digits. The `422` body has English `error.message` and Bangla `error.message_bn`. A blank NID is still allowed.
- **NID image:** `nid_front` / `nid_back` uploads must declare `image/jpeg`, `image/jpg`, `image/pjpeg`, `image/png`, or `image/webp`, and the bytes must be that same JPEG, PNG, or WEBP file. The size cap remains `MAX_KYC_IMAGE_BYTES` (5 MB).

## Private NID / KYC storage (Phase 0B)

Code: `app/services/private_kyc_storage.py`, `app/services/dropshipping_service.py`, `scripts/migrate_public_nid_to_private.py`. Schema is additive migration `0125` (`down_revision = "0124"`).

- **Private-only storage:** Dropshipper NID front and back images are stored exclusively in the private Cloudflare R2 bucket (`S3_PRIVATE_BUCKET`, with optional `KYC_S3_*` credentials falling back to `S3_*` and `CacheControl: private, no-store`), or in local non-public `PRIVATE_MEDIA_ROOT` (outside `MEDIA_ROOT`) during dev/test. Startup validation forbids `S3_PRIVATE_BUCKET == S3_BUCKET` and forbids `PRIVATE_MEDIA_ROOT` inside `MEDIA_ROOT`. In production (`ENVIRONMENT=production`), NID uploads fail closed with HTTP 503 (`kyc_storage_not_configured`) if private storage is unconfigured.
- **No public URLs or raw storage keys:** `dropshipper_profiles.nid_front_key` and `nid_back_key` hold opaque private object keys. Legacy `nid_front_url`/`nid_back_url` columns stay untouched for non-destructive rollback, are never written on new applies, and are never returned in any API payload. Profiles expose only boolean flags (`has_nid_front`, `has_nid_back`, `has_legacy_unmigrated_nid`).
- **Upload guards & opaque tokens:** `POST /api/v1/dropshipper/profile/upload` is rate-limited (`RATE_LIMIT_KYC_UPLOADS`), enforces `MAX_KYC_IMAGE_BYTES` (default 5 MB) and strict magic-byte sniffing (`JPEG`, `PNG`, `WEBP` only — rejecting GIF/SVG/HTML), allows NID uploads ONLY during initial apply (`profile is None`) or rejected re-apply (`status == rejected`), and allows `shop_logo` uploads only for applicants and non-suspended partners. NID uploads return a user-bound HMAC `upload_token` (never the raw key) plus a short-lived `preview_url`; `POST /api/v1/dropshipper/apply` verifies token ownership, side, expiry, and private object existence before saving keys.
- **Short-lived signed access (≤ 10 minutes):** Only `GET /api/v1/admin/dropshipping/partners/{profile_id}/nid-urls` (`dropshipping:read` RBAC) and `GET /api/v1/dropshipper/me/nid-urls` (owner-only) issue temporary signed URLs strictly clamped to `30..600` seconds (`KYC_SIGNED_URL_TTL_SECONDS`, default `300`). In local dev/test without R2, signed URLs point to `GET /api/v1/dropshipper/kyc-files/signed` (disabled with 404 in production and whenever R2 is active).
- **Non-destructive legacy migration:** `scripts/migrate_public_nid_to_private.py` defaults to `--dry-run`, copies legacy public NID files into private storage on `--apply`, verifies object existence and exact byte length before updating `nid_front_key`/`nid_back_key`, never deletes public originals, and prints `public_originals_for_later_deletion` for manual approval and cleanup.

## Dropship order routing & single-alert rule

Code: `app/services/dropship_routing_service.py`, `app/services/dropshipper_store_service.py`, `app/services/dropshipper_hybrid_service.py`, `app/services/dropship_order_service.py`, `app/services/telegram_notify.py`. Schema is additive migration `0126` (`down_revision = "0125"`).

- **Auto-forward switch ON:** New storefront orders route to Implesia immediately (`partner_fulfillment_status = "sent_to_implesia"`, `forwarded_source = "auto"`, `status = "new"` so Implesia's call-to-confirm flow still applies). Implesia gets exactly ONE alert (Telegram + staff Web Push + staff realtime `order.new`) labelled `DROPSHIP` with shop name, partner phone, customer COD total, wholesale total, and `auto-forwarded`. Partner receives an info notification in their preferred language (`bn` default).
- **Auto-forward switch OFF (or admin-locked OFF):** Order stays `pending_partner`. Implesia receives ZERO Telegram, push, or realtime alerts, and the order is excluded from `/api/v1/admin/orders/new`, `/api/v1/admin/orders/ready-to-pack`, and `/api/v1/admin/orders/print-data`. Partner receives an actionable notification (in-app + realtime + Web Push) with a deep link to Confirm & Send (`/dropshipper/orders?order={number}&action=confirm`). When the partner clicks Confirm & Send, Implesia gets the single alert labelled `partner-confirmed`.
- **Shared guard function:** Both auto-forward and manual Confirm & Send evaluate `dropship_routing_service.evaluate_forward_guards` (program enabled, approved profile, negative wallet limit, new-seller active-order cap, stock, and future plan holds). If a guard fails during auto-forward, the order stays `pending_partner` (with `inventory_held=False` on stock shortage), Implesia gets nothing, and the partner is alerted with the exact reason.
- **Single-alert idempotency:** `orders.implesia_alerted_at` is claimed atomically (`WHERE implesia_alerted_at IS NULL`) before dispatching Telegram, staff Web Push, and staff realtime events (with `orders.telegram_notified_at` as defense-in-depth). Retries and double-clicks never double-alert or double-forward.
- **Portal offline orders:** Go to Implesia when `send_to_implesia_now=true` and are labelled `DROPSHIP` (`partner-offline`). Retail (non-dropship) alerts are unchanged.
- **Admin auto-forward lock:** Staff with `dropshipping:write` can lock auto-forward OFF for a partner (`reason` required, audited via `DROPSHIPPER_AUTO_FORWARD_LOCKED`). Locked partners cannot re-enable auto-forward (`403 auto_forward_locked`) and see the reason in Shop Settings.
- **Activity attribution:** Order activity `detail` records `forwarded_by` (`auto` | `partner` | `admin`) and `forwarded_at`.

## Background Scheduler, Expiry Reminders, Order Hold & Nightly Summary (Phase 3B)

Code: `app/services/scheduler_service.py`, `app/services/dropship_expiry_service.py`, `app/services/redis_client.py`, `app/api/v1/endpoints/admin_scheduler.py`. Schema is additive migration `0128` (`down_revision = "0127"`).

- **Distributed scheduler:** In-process async loop started with FastAPI lifespan. Every job acquires a Redis lock (`lock:job:{job_name}`) so only one worker runs it; if Redis is unavailable, the job skips cleanly (`skipped_redis`) and logs. Every run is recorded in `scheduled_job_runs` with counts and error summary.
- **Unified expiry reminders:** `dropship_expiry_service.evaluate_subscription_lifecycle` is called by both the hourly `plan_expiry_reminders` job and lazy `resolve_effective_plan` so 7/3/1d pre-expiry reminders (configurable via `expiry_reminder_days`), "expired today", and "grace ends tomorrow" each fire at most once across in-app, realtime, web push, and email (`bn`/`en`) and are logged in `dropshipper_account_events`. Daily `admin_expiry_digest` summarizes subscriptions expiring within 7 days.
- **Expiry policy (`downgrade_to_free` vs `hold_new_orders`):** Under `hold_new_orders` (never when `launch_free_mode=true`), expiring past grace sets `order_hold_active=true`, alerts partner & admin (Telegram + in-app), blocks new storefront checkout (`403 partner_orders_on_hold` with shop contact), blocks portal offline orders, and pauses auto-forward. In-flight orders continue to deliver, settle, and withdraw normally. Renewal or manual payment approval releases the hold immediately (`order_hold_released`).
- **Awaiting-partner orders:** Hourly `pending_partner_orders` job sends a 24h partner reminder (`partner_reminded_24h_at` once) and auto-cancels after `pending_partner_autocancel_hours` (default 48h) through `order_service.update_order` (restoring stock and coupon) with a bilingual partner notice.
- **Nightly Telegram summary:** Daily at 21:00 Asia/Dhaka (configurable) to existing `TELEGRAM_CHAT_IDS` with today's orders/revenue, ready-to-pack `item x qty` list, dropship pending counts, pending payouts/apps, 3-day expiring subscriptions, and partners on hold.
## Subscription history, admin-configurable plans & launch free mode (Phase 4A)

Code: `app/services/dropship_history_service.py`, `app/services/dropship_subscription_service.py`, `app/services/dropshipping_service.py`, `scripts/backfill_dropship_history.py`. Schema is additive migration `0128` (`down_revision = "0127"`).

- **Append-only subscription periods (`dropshipper_subscription_periods`):** Every wallet purchase, auto-renewal, approved manual payment (`bkash`/`nagad`/`bank`), and admin grant (`admin_grant`) appends an immutable period row (`plan_id`, `billing_cycle`, `period_start`, `period_end`, `amount`, `payment_method`, `payment_reference`, `status`, `approved_by`, `reason`, `created_at`). `dropshipper_subscriptions` remains the "current" pointer.
- **Append-only account event timeline (`dropshipper_account_events`):** Central `dropship_history_service.record_account_event` records partner lifecycle (`application_submitted`/`approved`/`rejected`, `account_suspended`/`reactivated`), store publish/unpublish, plan purchases/renewals/changes/grants/cancellations/grace/expiry/downgrades, manual plan payments, payouts, top-ups, wallet adjustments, and auto-forward switches/locks. `sanitize_event_metadata` strips any secret, token, password, API key, or NID key recursively.
- **Admin-configurable plans & TBD pricing:** `dropshipper_plans` supports `name_bn`, `description_bn`, `max_templates` (`1` for Starter, `NULL` unlimited for paid), `allow_ad_profit_analytics`, `allow_priority_support`, `is_public`, `highlight_badge`, and `monthly_price_tbd` / `yearly_price_tbd`. The column has no Python default, so an explicit `NULL` stays unlimited. Migration `0138` fills Starter rows that were still `NULL` with `1`. When a cycle is marked TBD, the API returns `null` for that price, UI shows `"শীঘ্রই"` / `"Coming soon"`, and wallet/manual purchase is blocked with `422 plan_price_tbd`. Seeded plans set `allow_ad_profit_analytics` to false on Starter and true on Growth and Business. Seeded `highlight_badge` is empty on Starter, `Popular` on Growth, and `Best value` on Business. The Business and Growth tiers are not labelled `Pro`.
- **Launch Mode ("Free for all"):** Controlled via `dropshipping_settings.launch_free_mode`, `launch_notice_days` (default `14`), and `launch_free_ends_at`. When ON, public pricing hides paid plans and every approved partner gets all paid features (`launch_free_active=true`). Turning it OFF sets `launch_free_ends_at = now + launch_notice_days`; partners retain launch features with a countdown notice until `launch_free_ends_at`, then soft-downgrade to their real subscription or Starter without losing data or blocking Implesia orders/withdrawals.
- **Backend feature gating:** Storefront templates beyond default (`max_templates <= 1`) and ad-spend writes (`allow_ad_profit_analytics=false`) return `403 plan_feature_locked` on Starter unless Launch Mode is active. Grace period duration reads `dropshipping_settings.subscription_grace_days` (default `3`).
- **Admin grant & backfill:** `POST /api/v1/admin/dropshipping/partners/{profile_id}/subscription/grant` (`dropshipping:write`, reason ≥3 chars, audited via `DROPSHIPPER_PLAN_GRANTED`) grants/extends/changes a plan and records both period and timeline rows. `scripts/backfill_dropship_history.py` defaults to `--dry-run` and is idempotent under `--apply`.
## Admin Dropshipper Management Console (`feat/admin-dropshipper-console`, 2026-12-02)

- All `/api/v1/admin/dropshipping/console/*` endpoints require admin RBAC module `dropshipping` (`read` for GET/export, `write` for POST).
- Overview KPIs compute partners by status, pending payout/top-up/plan-payment queues, awaiting-partner orders, today's dropship orders & revenue (Asia/Dhaka), RTO rate, wallet liabilities, subscriptions expiring within 7 days, and partners on hold.
- Partner Orders tab computes `received`, `confirmed`, `sent_to_implesia`, `delivered`, `cancelled`, `returned`, `delivery_rate`, `cancel_rate`, `rto_rate`, and source split (`storefront`, `offline`, `external`) for any selected date range.
- Subscriptions Overview computes active paid counts by plan, new vs renewals this month, expired/grace/hold counts, MRR estimate, and monthly revenue from approved manual payments + wallet subscription payments.
- Admin plan grants (`POST /console/partners/{id}/grant-plan`) and internal staff notes (`POST /console/partners/{id}/notes`) require a non-empty reason/body, append to `dropshipper_account_events`, and record an `AuditEvent`.
- All `.xlsx` exports escape formula-leading cells (`=`, `+`, `-`, `@`) and format timestamps in `Asia/Dhaka`.
## Dropship Inventory Reports & Catalog Excel Import (`feat/dropship-inventory-reports`, 2026-12-02)

- Demand vs Stock computes per-product active partner listings, awaiting/sent/delivered/returned units, stock held by awaiting-partner orders (`inventory_held=True`, `partner_fulfillment_status='pending_partner'`, `status='new'`), available stock, 7d/30d combined (dropship + retail) velocity & days of cover, low-stock flag, and suggested reorder qty (`lead_days`, default 7).
- Dropship Catalog Excel Import uses blank template → preview (validating unknown SKU, boolean flag, non-negative ints, `dropship_price >= cost_price`, `min_sell_price <= max_sell_price`, `min_sell_price >= dropship_price`) → confirm (persists before/after snapshot in `dropship_catalog_import_batches` + `AuditEvent`) → one-click undo (restores exact before values + `AuditEvent`).
- Out-of-stock Implesia items (`quantity <= 0` or `status != 'available'`) are strictly blocked (`409 out_of_stock`) on partner storefront checkout. Optional partner low-stock notifications default to OFF (`dropshipping_settings.notify_partners_on_low_stock = False`).
- Product-level `sku` is optional and case-insensitively unique when non-empty (partial index `uq_products_sku_lower`); blank/NULL SKUs are allowed on multiple products and fall back on storefronts to `IMP-...`. `dropship_suggested_price` (when set, validated `>= dropship_price` and within `[min_sell_price, max_sell_price]`) is the primary source for `suggested_retail_price` / `default_selling_price` in the dropshipper catalog (falling back to retail `price` when unset). `dropship_notes` (max 500 chars) is partner-only and never exposed on public retail product APIs.
## Phase 4B — Dropshipper Portal UX (`feat/p4b-portal-ux`, 2026-12-02)

- Partner onboarding checklist computes 7 live steps (`add_email`, `verified_payout`, `first_product`, `set_prices`, `go_live`, `share_store_link`, `first_order`), persists `onboarding_dismissed_at` & `onboarding_store_shared_at`, and exposes optional admin-configured `onboarding_help_video_url`.
- `POST /api/v1/dropshipper/catalog/bulk-add` adds eligible Implesia catalog items to the partner's store with suggested selling prices; `POST /api/v1/dropshipper/orders/bulk-confirm` forwards multiple `pending_partner` orders through `send_order_to_implesia`.
- `GET /api/v1/dropshipper/billing/history` returns the partner's own manual & wallet subscription payments matching admin records.
- `POST /api/v1/dropshipper/wallet/payout-account-change` allows one pending payout account change request per partner (blocks duplicate pending with `409`).
## Consolidated Dropshipping Rules Reference (Phases 0–6)

Single-place reference for all active dropshipping rules across order routing, plans, reminders, holds, payouts, and reports:

- **Order Routing & Auto Order Transfer (`auto_forward_orders`):**
  - Switch ON + shared guards pass → immediate `sent_to_implesia` (`status = "new"`, `forwarded_source = "auto"`), 1 DROPSHIP Telegram/push/realtime alert (`auto-forwarded`), partner info alert.
  - Switch ON + guard fails → held as `pending_partner`, 0 Implesia alerts, partner alerted with exact reason (`wallet_limit_exceeded`, `active_order_limit_reached`, `insufficient_stock`, `plan_hold`).
  - Switch OFF or Admin-locked OFF (`auto_forward_locked = true`) → `pending_partner`, 0 Implesia alerts, excluded from `/admin/orders/new`, `/ready-to-pack`, and `/print-data`; manual Confirm & Send runs the same shared guard and fires 1 `partner-confirmed` alert.
  - Portal offline orders route to Implesia when `send_to_implesia_now = true` (`partner-offline`). Retail orders are never affected.
- **Plans, Billing & History:**
  - Partners subscribe to Free or Paid tiers (monthly/yearly) via `dropshipper_plans` and `dropshipper_subscriptions`. Manual payment verification (`dropshipper_plan_payment_requests`) activates/extends the subscription and writes immutable billing history entries.
- **Expiry Reminders & Hold:**
  - Scheduled job sends bilingual (`bn`/`en`) email + in-app reminders before plan expiry (e.g. 7d / 3d / 1d).
  - Expired paid plans transition to `hold` / `expired`: storefront publishing and auto-forwarding are blocked (`plan_hold`) until renewed or downgraded; existing delivered orders and wallet balances stay intact.
- **Wallet, Payouts & COD Reconciliation:**
  - Wholesale cost and delivery/RTO charges settle in `dropshipper_wallet_transactions`; profits unlock after `payout_unlock_days` (and `require_cod_reconciled` when enabled).
  - Payout requests enforce `min_withdrawal_amount` and supported `payout_methods`; admin approval records `transaction_id` and audit events.
- **Reports & Analytics:**
  - Dropshipper & admin reports aggregate delivered revenue, wholesale cost, net profit, RTO rate, ad spend ROI, and stock/inventory snapshots without leaking Implesia retail cost prices to partners.

## Customer Self-Service & Product Feed (Phase 6B)

Code: `app/models/return_request.py`, `app/schemas/customer_self_service.py`, `app/services/customer_self_service.py`, `app/services/product_feed_service.py`, `app/api/v1/endpoints/customer_orders.py`, `app/api/v1/endpoints/admin_orders.py`, `app/api/v1/endpoints/feeds.py`. Schema: additive migration `0137_p6b_customer_feed.py` (`down_revision = "0136"`).

- **Self-Cancel (`POST /api/v1/customer/orders/{order_number}/cancel`):** Allowed ONLY for the order owner while `status == "new"` (other statuses return `409 order_cannot_self_cancel`). Reason is required (3–400 chars), appended to `order.notes`, and routed through `order_service.update_order` so stock restoration, coupon rollback, activity logging, and Telegram cancel alerts execute via the single canonical cancel path.
- **Return / Replacement Requests (`POST /api/v1/customer/orders/{order_number}/return`):** Allowed ONLY for the order owner on `delivered` orders within `RETURN_WINDOW_DAYS` (default `3`, configurable `1..30`) of `delivered_at` (expired window returns `422 return_window_expired`; duplicate active request returns `409 return_request_exists`). Evidence photos (`POST /api/v1/customer/returns/upload-photo`) are stored exclusively in private storage (`private_kyc_storage` under `returns/{user_id}/evidence/...` — NEVER public `/media`) and served only via short-lived signed URLs (`<= 600s`). Submission queues an admin Telegram alert and places the request in Admin Returns Queue (`GET /api/v1/admin/orders/returns`, `PATCH /api/v1/admin/orders/returns/{id}`). **No automatic refunds are ever issued.**
- **Reorder ("আবার কিনুন") (`POST /api/v1/customer/orders/{order_number}/reorder`):** Inspects each line item on a past order owned by the user, verifies the live product (and active variant) is published and in stock, adds purchasable items to the user's cart via `cart_service.add_item` at **current live prices** (never historical order prices), and returns a summary of `added_count`, `skipped_count`, and per-item outcomes.
- **Product XML Feed (`GET /api/v1/feeds/products.xml`):** Public, rate-limited, 60s Redis-cached (`pub:products:feed:xml`) RSS 2.0 + Google Shopping (`g:`) XML feed compatible with Meta Commerce Manager and Google Merchant Center. Includes only `published = true`, `status = "available"`, `price > 0`, and in-stock (`quantity IS NULL OR quantity > 0`) products with HTML-stripped clean titles/descriptions, `BDT` prices, and `g:sale_price` (with `g:price` set to `compare_at_price`) when discounted.



## Phase 0 (MP00) — Money Safety, COD Reconciliation, CMS Dropshipping Link & Smoke Checks (2026-12-06)

- **Verified payout account enforcement:** `POST /api/v1/dropshipper/payouts` pays out exclusively to the partner's verified `payout_method` / `payout_account_number` stored on `dropshipper_profiles`. Requests with a missing account (`payout_account_required`), a pending payout account change (`payout_account_pending_verification`), or a mismatched destination (`payout_account_mismatch`) are rejected with `422`.
- **Dropship order hard-delete protection:** Dropshipping orders (any order with `dropshipper_id != NULL`, `channel = 'dropship'`, or any `dropshipper_wallet_transactions` row) can **never** be hard-deleted, including through the superadmin `DELETE /api/v1/admin/orders/{order_id}` impact-delete path (`422 dropship_order_hard_delete_forbidden`). Cancel or mark returned instead. Retail orders remain unchanged.
- **How Cash-on-Delivery (COD) reconciliation works:**
  1. When a dropship order is marked **delivered**, the partner's profit is credited to `pending_balance` with `unlock_at = delivered_at + payout_unlock_days`.
  2. During `settle_matured_pending_profits()`, each matured pending profit row (`unlock_at <= now`) is checked against `dropshipping_settings.require_cod_reconciled`:
     - If `require_cod_reconciled = false`: the matured profit unlocks immediately from `pending_balance` to `available_balance`.
     - If `require_cod_reconciled = true`: the order's `CourierShipment` row must also have `settled_at IS NOT NULL` (meaning Steadfast COD cash has been reconciled/settled in Implesia's courier ledger). Until `settled_at` is recorded, the profit remains in `pending_balance` and cannot be withdrawn.
- **WebSocket origin validation:** `WS /api/v1/ws` validates the HTTP `Origin` header against `CORS_ORIGINS` + `ADMIN_BASE_URL` before calling `websocket.accept()`. Unknown origins are rejected with WebSocket close code `1008` (HTTP 403 handshake failure).
- **One-click CMS Dropshipping link:** Admin CMS header (desktop + mobile) and footer editors expose an idempotent, append-only, undoable action that appends `/dropshipping` without modifying or reordering saved links. Detection is href-based (`/dropshipping`, case/trailing-slash/query agnostic), so links under any label (e.g., Bangla `"ড্রপশিপিং"`) are never duplicated.

## Dropshipper Multi-Payout Methods & Hybrid RTO Safety Reserve (Phase 9B)
- **Saved Payout Methods (`dropshipper_payout_methods`):** Approved dropshippers can save multiple payout destinations (`bkash`, `nagad`, `rocket`, `bank` with bank/branch/routing number), mark a default (kept synced with legacy `dropshipper_profiles` payout columns for backward compatibility), and select any verified saved method via `payout_method_id` when submitting a withdrawal.
- **Hybrid RTO Safety Reserve:** Admin-configurable `dropship_rto_reserve_amount` (default `500` BDT; optional per-partner `rto_reserve_override` for Trusted Sellers). When the partner has `> 0` active/in-transit orders (`confirmed`, `packed`, `shipped`), `withdrawable_balance = max(0, available_balance - reserve_amount)` and withdrawals above `withdrawable_balance` are rejected with `rto_reserve_required`. When `0` orders are in transit, the reserve is `0` and 100% of `available_balance` is withdrawable.
