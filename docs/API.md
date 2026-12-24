# API

Generated from the FastAPI routers (`app/api/v1/router.py` and `app/api/v1/endpoints/`). Routes are under `/api/v1` unless noted. Regenerate this list when a router changes.

## Access levels

- **public**: no token. Storefront and shopper calls. Carts identify a guest by the `X-Cart-Token` header.
- **signed-in customer**: a valid customer access token (`Authorization: Bearer …`, role `customer`) for `/api/v1/customer/...` and review write/check routes.
- **any signed-in staff**: a valid staff access token (`Authorization: Bearer …`), any role (`viewer`, `editor`, `superadmin`).
- **admin (editor, superadmin)**: `require_editor`. A `viewer` or `customer` gets 403.
- **admin (superadmin only)**: `require_superadmin`.
- **built-in viewer**: `read_only` allows reports, inventory, coupons, delivery rates, pricing settings, reviews, `GET /admin/orders/new`, `GET /admin/customers/report`, and `POST /admin/customers/report/courier-check`. Other writes stay 403. It also does not allow GET on the dashboard, admin products (including cost price), inquiries, CMS, carts, or the order list. Those stay 403 until that viewer is granted `read_write` or `full` on the module. `editor` and above still read them with `read_only`.
- A protected route without a token answers 401. A role that is too low answers 403.

## Errors

- Default envelope: `{"error": {"code", "message", "details"}}` (422 validation, 404 not found, 409 conflict, 401/403 auth).
- `422` `validation_error` from a rejected request body, query, or path: `error.message` lists each invalid field and that field's validation message (`email: …; password: …`). `error.code` stays `validation_error`. `error.details` stays the FastAPI/Pydantic error list (`type`, `loc`, `msg`, and the rest of each item).
- `POST /admin/products` only: `{"errors": [{"field", "message", "fix"}]}` with Bengali text, status 400 / 409 / 500. See BUSINESS_LOGIC.md.
- Admin routers mounted with `audit_admin_write` record successful writes in the audit log.

## Public catalog cache

Anonymous `GET` of an allowlisted catalog/storefront route returns `Cache-Control: public, max-age=0, s-maxage=60, stale-while-revalidate=300` on HTTP 200. The same URL with `Authorization`, any `Cookie`, a non-200 status, or a `Set-Cookie` response stays `Cache-Control: no-store`. `Vary` keeps CORS `Origin` and includes `Accept-Encoding`. Auth is Bearer JWT; the API sets no session cookies.

Allowlisted paths: `/products`, `/products/{id}`, `/products/by-slug/{slug}`, `/products/{id}/reviews`, `/search`, `/categories/tree`, `/categories/{slug}`, `/categories/{slug}/products`, `/home/*`, `/pages/*`, `/site/header`, `/site/footer`, `/site/contact`, `/site/settings`, `/site/payment`, `/delivery`, `/public/dropshipping/plans`, `/public/dropshipping/settings`, `/public/dropshipping/catalog-preview`.

`/auth`, `/cart`, `/orders`, `/admin`, `/dropshipper`, `/customer`, checkout, and every mutating method stay `no-store`. Public store visibility JSON (`GET /public/stores/{slug}`, `/routing`, `/products`, `/products/{product_slug}`, `/lp/{product_slug}`) stays `private, no-store`.

## Product endpoints in brief

- `POST /admin/products` (multipart): `payload` = JSON product (`ProductCreate`), `images` files with `image_alts` JSON list, optional `quality_image` + `quality_image_alt`, `videos` files with `video_alts` JSON list, `thumbnails` files with `thumbnail_targets` JSON list (gallery item id or `video:<n>`). New files are appended after the `content.gallery` items in the payload. Returns `AdminProductRead` (201).
- `PATCH /admin/products/{id}` (multipart): same parts, `payload` = partial `ProductUpdate`. Errors use the default envelope (422, English); a taken `slug` returns 409 `{"errors": [{"field": "slug", "message", "fix"}]}`.
- SEO: create/update take `seo_title` (≤120), `seo_description` (≤320), `seo_keywords` (≤500); update also takes `slug`. `AdminProductRead` and `PublicProductDetail` return the three SEO fields (`""` when unset).
- `cost_price` (number, two decimal places, `>= 0`, or `null`) is accepted on `POST` and `PATCH /admin/products` (both product-level and per-variant inside `variants[]`) and returned on admin product list, get, create, and update (`AdminProductCard` / `AdminProductRead` / `VariantRead`). Omitted on PATCH keeps the stored value; `null` clears it. A negative value is 400 on create (`errors[].field` = `costPrice`) and 422 on update. Editor or above only; a viewer gets 403. Public product responses never include `cost_price`.
- `supplier_id` (optional UUID of an active, non-deleted supplier, or `null` to clear) is accepted on `POST` and `PATCH /admin/products`. Admin product list & detail return `supplier_id`, `supplier_name`, and `supplier` (`{id, name}` or `null`). `GET /api/v1/admin/products` also accepts optional `supplier_id` filter. Public product responses never include supplier fields.
- `sku` (optional `VARCHAR(64)`, case-insensitive unique partial index when non-empty; duplicate returns `409`), `dropship_suggested_price` (optional `INTEGER >= 0`, must be `>= dropship_price` and within `[min_sell_price, max_sell_price]` when set), and `dropship_notes` (optional `VARCHAR(500)`) are accepted on `POST` and `PATCH /admin/products` and returned on admin product schemas. Public retail responses (`PublicProductCard` / `PublicProductDetail`) expose `sku` only (never `dropship_suggested_price` or `dropship_notes`); approved dropshipper catalog endpoints (`GET /dropshipper/catalog`, `GET /dropshipper/catalog/{product_id}`) expose `sku`, `dropship_suggested_price` (primary source for `suggested_retail_price` / `default_selling_price`), and `dropship_notes`. `SpecGroup` includes universal `"warranty"` alongside legacy values (`fabric`, `construction`, `customization`, `timeline`).
- `DELETE /admin/products/{id}`: 204.
- `DELETE /admin/products/bulk`: body `{"ids": ["<uuid>", ...]}` (1–100 after de-duplication). Returns `{"requested", "deleted", "deleted_ids", "skipped": [{"id", "reason": "not_found", "message"}], "failed": [{"id", "reason": "error", "message"}]}`.
- `GET /products/by-slug/{slug}` and `GET /products/{id}`: `PublicProductDetail`, published products only. `by-slug` also resolves a product's old slugs (`product_slug_redirects`). `gallery` items carry `kind` (`image`/`video`/`youtube`), `src`, `youtube_id`, `alt`, `thumbnail` (custom thumbnail or empty).
- Public product cards (`GET /products`, category product lists) and `PublicProductDetail` include `updated_at` (ISO datetime). New products without an explicit `slug` get a transliterated slug for Bengali titles (`smart-ghori`).

## Outside `/api/v1`

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| GET | `/` | public | service info |
| GET | `/health/live` | public | liveness probe |
| GET | `/health/ready` | public | checks the database and Redis |
| GET | `/metrics` | metrics token (setting `METRICS_TOKEN`) | Prometheus metrics |
| GET, HEAD | `/media/{folder}/{name}` | public | With R2 configured, `307` to `MEDIA_PUBLIC_BASE_URL/{folder}/{name}`. Otherwise the file on disk. Stored values stay `/media/...`. |
| GET | `/docs`, `/redoc`, `/openapi.json` | public in `local` and `test` | Disabled (`404`) when `ENVIRONMENT` is `staging` or `production`. |

## Storefront Builder Engine (`/api/v1/dropshipper/store/builder/*`)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| GET | `/dropshipper/store/builder/registry` | approved dropshipper | Returns the 23 v1 section specs (variants, allowed pages, field schemas). |
| GET | `/dropshipper/store/builder/templates` | approved dropshipper | Lists active storefront templates with `locked` computed per plan entitlement. |
| GET | `/dropshipper/store/builder/draft` | approved dropshipper | Returns active draft version (lazily created from published version or legacy store). |
| PUT | `/dropshipper/store/builder/draft` | approved dropshipper | Validates & sanitizes style tokens, pages, and sections; enforces plan limits. |
| DELETE | `/dropshipper/store/builder/draft` | approved dropshipper | Discards active draft version. |
| POST | `/dropshipper/store/builder/publish` | approved dropshipper | Promotes draft to an immutable published version, archives prior, prunes beyond plan retention. |
| POST | `/dropshipper/store/builder/apply-template` | approved dropshipper | Applies template preset to draft while preserving matching section content; enforces entitlement. |
| GET | `/dropshipper/store/builder/versions` | approved dropshipper | Lists version history (draft, published, archived). |
| POST | `/dropshipper/store/builder/versions/{version_id}/restore` | approved dropshipper | Clones a historical version into the active draft. |
| POST | `/dropshipper/store/builder/preview-token` | approved dropshipper | Generates an HMAC-SHA256 signed expiring draft preview token (30m TTL). |
| GET | `/public/stores/{slug}/reviews` | public | Returns real published `ProductReview` entries for products listed in the store (optional `product_slug`, empty list when none). |
| GET | `/public/stores/{slug}/draft-preview` | public (signed token) | Verifies `?token=...`, returns draft `PublicStorefrontRead` with `Cache-Control: no-store` and `X-Robots-Tag: noindex, nofollow`. |
## Fake-Order & Return-Risk Check (`/api/v1/...`)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| GET | `/admin/customers/risk-check` | staff (`orders:read`) | Query `phone`, optional `refresh_courier=false`. Returns unified `AdminOrderRiskRead` (own-DB + courier + bilingual reasons + `call_first` + `advance_required`). Audited with masked phone. |
| GET | `/dropshipper/risk-check` | approved dropshipper | Query `phone`. Returns partner-safe `PartnerOrderRiskRead` (aggregate counts + bilingual reasons only; zero raw courier payload or cross-store PII). Audited with masked phone. |
| POST | `/admin/orders/{order_id}/risk-advance-override` | staff (`orders:write`) | Body `{"reason": "..."}` (min 3 chars). Records audited override allowing a high-risk order to proceed when `risk_require_advance_on_high=true`. |
## Transparent Wallet & Fixed Payout Schedule (`/api/v1/...`)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| GET | `/dropshipper/wallet/transactions/{tx_id}/order-breakdown` | approved dropshipper | Partner-safe per-order profit breakdown (selling, wholesale, fees, net profit; zero internal cost/supplier). |
| GET | `/dropshipper/wallet/statement.xlsx` | approved dropshipper | Downloads partner wallet statement XLSX (optional `date_from`, `date_to` in Asia/Dhaka). |
| POST | `/dropshipper/payouts/{payout_id}/cancel` | approved dropshipper | Cancels own pending payout strictly before scheduled cutoff; refunds locked -> available. |
| GET | `/admin/dropshipping/payouts/overview` | staff (`dropshipping:read`) | Total partner liability (pending + available + locked), next payout run date/total, overdue count/total, and upcoming run-date breakdown. |
| POST | `/admin/dropshipping/wallets/reconcile` | staff (`dropshipping:write`) | Runs ledger vs stored balance reconciliation across all partners and alerts admin on mismatch. |
## Partner-Branded Invoice & Packing Slip (`/api/v1/...`)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| POST | `/dropshipper/orders/print-data` | approved dropshipper | Body `{"ids": [...]}` (up to 100 UUIDs). Returns partner-owned `PrintData` enriched with white-label shop name/logo/phone/address, `hide_powered_by`, and `tracking_page_url`. Foreign/retail IDs are placed in `missing`. |
## Dropshipper Marketing Kit (`/api/v1/dropshipper/marketing-kit/*` & `/api/v1/public/stores/*`)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| GET | `/dropshipper/marketing-kit/products/{product_id}` | approved dropshipper | Returns 3 Bangla caption templates, media list, store/price warnings, custom footer, and per-product stats. |
| GET | `/dropshipper/marketing-kit/products/{product_id}/download.zip` | approved dropshipper | Rate-limited `12/minute`. Streams disk-spooled ZIP with UTF-8 BOM `caption.txt` + clean product media (25 MB cap). Zip media is read from contained `/media/...` files or the configured public media host only. |
| POST | `/dropshipper/marketing-kit/products/{product_id}/share` | approved dropshipper | Rate-limited `60/minute`. Records share event (`facebook`/`whatsapp`/`messenger`/`copy_caption`/`copy_link`/`web_share`) and returns updated stats (202). |
| PATCH | `/dropshipper/marketing-kit/footer` | approved dropshipper | Saves partner's remembered `marketing_footer` (max 300 chars). |
| GET | `/dropshipper/marketing-kit/stats` | approved dropshipper | Returns `total_shares`, `total_visits`, `total_attributed_orders`, and `most_shared` top products. |
| POST | `/public/stores/{slug}/marketing-visit` | public | Rate-limited `120/minute`. Records bot-filtered, 30m session-deduped storefront product visit from `?utm_campaign=kit` (zero IP/PII, 202). |

## Customer Password Reset & Email Verification (`/api/v1/customer/...`)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| POST | `/customer/auth/forgot-password` | public | Body `{identifier, turnstile_token?}`. Rate-limited per IP + per identifier; Turnstile verified. Always returns identical generic `200 {message}`. Staff accounts out of scope. |
| GET | `/customer/auth/reset-password/validate` | public | Query `?token=...`. Returns `{valid, expires_at}` without consuming token. |
| POST | `/customer/auth/reset-password` | public | Body `{token, new_password}`. Single-use; revokes all user sessions & refresh tokens; sends bilingual `password_changed` email. |
| POST | `/customer/email/send-verification` | signed-in customer | Rate-limited. Sends one-time verification link (`{sent, already_verified, message}`). `422 email_required` if no email on profile. |
| POST | `/customer/auth/verify-email` | public | Body `{token}`. Consumes one-time link and sets `users.email_verified_at`. |
## Dropshipping Badges & Notification Preferences (Phase 3A)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| GET | `/admin/dropshipping/badges` | `dropshipping:read` | Pending counts: `pending_applications`, `pending_payouts`, `pending_topups`, `pending_plan_payments`, `pending_account_changes`, `awaiting_partner_orders`, `total`. |
| GET | `/dropshipper/notification-preferences` | signed-in partner | Returns per-category channel preferences (`order_updates`, `incomplete_checkouts`, `store_updates`, `money_payouts`, `account_security`). |
| PATCH | `/dropshipper/notification-preferences` | signed-in partner | Updates toggleable categories (`in_app`, `push`); locked categories (`money_payouts`, `account_security`) always remain ON. |

## Customer Self-Service, Admin Returns Queue & Product XML Feed (Phase 6B)

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| POST | `/customer/orders/{order_number}/cancel` | signed-in customer | Body `{reason}`. Allowed only while order `status == "new"` (`409` otherwise). Delegates to canonical `order_service.update_order`. |
| POST | `/customer/orders/{order_number}/reorder` | signed-in customer | Adds published, in-stock items from past order to cart at current live prices; returns `{added_count, skipped_count, items}`. |
| POST | `/customer/returns/upload-photo` | signed-in customer | Multipart `file` (`JPEG`/`PNG`/`WEBP`). Stored in private storage (`returns/{user_id}/evidence/...`), returns `{upload_token, preview_url, expires_at}`. |
| POST | `/customer/orders/{order_number}/return` | signed-in customer | Body `{request_type, reason, photo_tokens}`. Delivered orders within `RETURN_WINDOW_DAYS` (default 3). Queues Telegram alert; **no automatic refund**. |
| GET | `/customer/returns` | signed-in customer | Lists the customer's return/replacement requests with status and short-lived signed photo URLs. |
| GET | `/admin/orders/returns` | admin (`orders:read`) | Optional `?status=pending\|approved\|rejected\|completed`. Lists return queue with signed photo URLs. |
| PATCH | `/admin/orders/returns/{return_id}` | admin (`orders:write`, audited) | Body `{status, admin_note}`. Updates status and notifies customer; **never issues automatic refund**. |
| GET | `/feeds/products.xml` | public (rate-limited, 60s Redis cached) | RSS 2.0 + Google Shopping (`g:`) XML feed of published, in-stock products for Meta Commerce Manager & Google Merchant Center. |

## Realtime WebSocket & Tickets

Short-lived single-use tickets authenticate WebSocket connections without putting JWTs in query strings or holding PostgreSQL sessions open inside the WebSocket loop.

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/auth/ws-ticket` | any signed-in staff (`admin_access=true`) | — | `WSTicketResponse` (`ticket`, `expires_in=30`, `scope="admin"`, `channels`) |
| POST | `/api/v1/customer/ws-ticket` | signed-in customer | — | `WSTicketResponse` (`ticket`, `expires_in=30`, `scope="customer"`, `channels`) |
| WS | `/api/v1/ws?ticket={token}` | single-use 30s ticket | JSON frames (`ping`, `typing`, `subscribe_conversation`, `unsubscribe_conversation`) | JSON event envelopes (`connected`, `pong`, `order.new`, `notification.created`, `notification.unread`, `typing`, `subscribed`, `error`) |

- Tickets expire after 30s and are atomically consumed on connect (`GETDEL`); missing, invalid, expired, or reused tickets close with code `4001`.
- Limits: max 5 concurrent sockets per user (6th closes with `4008`), max frame size 4 KB (`1009`), 60s idle heartbeat timeout (`4000`), sliding-window rate limit 20 events / 10s (`rate_limited` error frame).
- Channels: `rt:user:{user_id}` (always), `rt:staff:orders` (staff with `orders` read access), `rt:staff:communication` (staff with `inquiries`/`reviews`/`communication` read access), `rt:conv:{conversation_id}` (on authorized `subscribe_conversation`).

## `admin/audit-events`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/audit-events` | admin (superadmin only) | — | `Page[AuditEventRead]` |

## `admin/badges`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/badges` | admin (editor, superadmin) | — | `BadgeAdminList` |
| POST | `/api/v1/admin/badges` | admin (editor, superadmin) | `BadgeWrite` | `BadgeAdminRead` |
| GET | `/api/v1/admin/badges/{badge_id}/delete-impact` | superadmin | — | `BadgeDeleteImpact` |
| DELETE | `/api/v1/admin/badges/{badge_id}` | superadmin | optional `BadgeDeleteRequest` | `BadgeDeleteResult` |
| GET | `/api/v1/admin/badges/{badge_id}` | admin (editor, superadmin) | — | `BadgeAdminRead` |
| PATCH | `/api/v1/admin/badges/{badge_id}` | admin (editor, superadmin) | `BadgeUpdate` | `BadgeAdminRead` |

## `admin/carts`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/carts` | admin (editor, superadmin) | — | `AdminCartList` |
| GET | `/api/v1/admin/carts/{cart_id}` | admin (editor, superadmin) | — | `AdminCartRead` |

## `admin/categories`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/categories` | admin (editor, superadmin) | — | `CategoryAdminList` |
| POST | `/api/v1/admin/categories` | admin (editor, superadmin) | multipart form | `CategoryAdminRead` |
| PUT | `/api/v1/admin/categories/order` | admin (editor, superadmin) | `CategoryOrder` | `CategoryAdminList` |
| DELETE | `/api/v1/admin/categories/{category_id}` | admin (editor, superadmin) | — | `Message` |
| GET | `/api/v1/admin/categories/{category_id}` | admin (editor, superadmin) | — | `CategoryAdminRead` |
| PATCH | `/api/v1/admin/categories/{category_id}` | admin (editor, superadmin) | multipart form | `CategoryAdminRead` |

## `admin/dashboard`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/dashboard` | admin (editor, superadmin) | — | `DashboardOverview` |

Query: `range` is `today`, `yesterday`, `7d` (default), `30d`, `this-month`, `last-month`, or `custom`. Custom also needs `from` and `to` (`YYYY-MM-DD`, Asia/Dhaka). Longer than 366 days is 422. Revenue, orders, customers, pending, statuses, best sellers, areas, categories, and the chart follow `ordered_at` when it is set, otherwise `created_at`. Cancelled and returned orders are left out of revenue. `delivered.value` counts orders whose `delivered_at` is in the window, including an order that was later returned. `statuses` has seven slices: `new`, `confirmed`, `packed`, `shipped`, `delivered`, `cancelled`, `returned`. The figures are SQL aggregates. `Cache-Control: no-store`. Viewer is 403.

## `admin/reports`

Read-only sales and stock reports. Any signed-in staff, including `viewer`. There is no write route. Anonymous is 401. Every route is `Cache-Control: no-store`. Dates are inclusive Asia/Dhaka days. How each number is defined is in BUSINESS_LOGIC.md (Sales reports).

Shared query: `preset` (`today`, `7d`, `this_week`, `this_month`, `last_month`, `this_year`) or both `from` and `to` (`YYYY-MM-DD`). Sending both a preset and dates, sending neither, sending `from` after `to`, or a range longer than 366 days is 422. Optional `product_id`, `category_id` (that category and its descendants), `supplier_id`, `channel` (at most 32 characters), `origin` (`online`, `offline`), and `profit_filter` (`all`, `profit`, `loss`, `unknown_cost`). An unknown product, category, or supplier is 422. A channel does not match orders whose `channel` is NULL. `grain` (`day`, `week`, `month`) applies to the trend only. `sort` (`revenue`, `profit`, `margin`, `units_sold`, `cost`, `stock_value`) applies to `/products` and `/products/export`.

`cost_price` and `unit_cost` appear on the profit, profit-loss, product, channel, supplier, and stock reports (plus `GET /api/v1/admin/products/{product_id}/analytics`). They are not added to public product or order responses.

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/reports/sales` | any signed-in staff | — | `SalesSummary` |
| GET | `/api/v1/admin/reports/sales/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/profit` | any signed-in staff | — | `ProfitReport` |
| GET | `/api/v1/admin/reports/profit/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/profit-loss` | any signed-in staff | — | `ProfitLossReport` |
| GET | `/api/v1/admin/reports/profit-loss/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/products` | any signed-in staff | — | `ProductReport` |
| GET | `/api/v1/admin/reports/products/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/channels` | any signed-in staff | — | `ChannelBreakdownReport` |
| GET | `/api/v1/admin/reports/channels/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/suppliers` | any signed-in staff | — | `SupplierPerformanceReport` |
| GET | `/api/v1/admin/reports/suppliers/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/stock` | any signed-in staff | — | `StockReport` |
| GET | `/api/v1/admin/reports/stock/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/movements` | any signed-in staff | — | `MovementReport` |
| GET | `/api/v1/admin/reports/movements/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/delivery` | any signed-in staff | — | `DeliveryReport` |
| GET | `/api/v1/admin/reports/delivery/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/trend` | any signed-in staff | — | `TrendReport` |
| GET | `/api/v1/admin/reports/trend/export` | any signed-in staff | — | `.xlsx` |
| GET | `/api/v1/admin/reports/coupons` | any signed-in staff | — | `CouponReport` |
| GET | `/api/v1/admin/reports/coupons/export` | any signed-in staff | — | `.xlsx` |

- Products and stock also take `page` (1–10000, default 1) and `page_size` (1–100, default 20). Export ignores the page and stops at 20,000 rows.
- `ProfitLossReport` returns the full P&L waterfall (`gross_sales`, `product_discount`, `coupon_discount`, `manual_discount`, `delivery_charge`, `returned_order_value`, `net_realized_sales`, `total_cost`, `gross_profit`, `loss_amount`, `net_profit`, `margin_percent`, `collected_amount`, `due_amount`, `unknown_cost_lines`, `unknown_cost_units`, `unknown_cost_revenue`). `ProfitReport` also exposes `loss_amount` and `net_profit`.
- `ProductReportRow` includes `slug`, `sku`, `category_name`, `supplier_id`, `supplier_name`, `avg_selling_price`, `unit_cost_avg`, `current_cost_price`, `current_stock`, `stock_value`, `is_loss`, `returned_units`, and `return_value`; `/products` supports SQL `sort` and `profit_filter`.
- `ChannelBreakdownReport` splits realized metrics by `origin` (`online` / `offline`) and by `payment_method` (`cod`, `bangla_qr`, `cash`, `bkash`, `nagad`, `card`, `due`).
- `SupplierPerformanceReport` returns per-supplier linked product counts, purchase counts/units/spend (in window by `purchased_on`), realized sales/COGS/net_profit/margin, and current stock units/value.
- `StockReport` includes `selling_price`, `potential_retail_value`, `expected_profit_on_hand`, and `supplier_name` per row, plus `potential_retail_value`, `expected_profit_on_hand`, and `missing_cost_count` on `summary`.
- Stock on hand ignores the date window (`period_applies: false`) and the channel (`channel_applies: false`). Movements ignore the channel the same way.
- The workbook states the report name, timezone, from, to, preset, product, category, supplier, channel, origin, profit filter, and whether the channel filter applied. Money columns are numeric cells.
- `MovementReport` uses the JSON key `return` for the return total. A sale quantity is negative.
- `SalesSummary` exposes `coupon_discount` and `manual_discount` separately (whole taka; both are included inside `discount`). Returned orders (`status = 'returned'`) are excluded from realized sales, profit, product sales, and trend aggregates; `DeliveryReport` includes `returned_value` and `ProductReportRow` includes `return_value` separately. The sales workbook includes "Coupon discount" and "Manual discount" columns.
- `CouponReport` counts active redemptions placed in the window (`created_at`, not `delivered_at`). Cancelled uses are omitted. Returned orders stay. `product_id`, `category_id`, and `channel` are accepted by the shared query and ignored (`channel_applies: false`).

```json
{
  "filters": {
    "timezone": "Asia/Dhaka",
    "preset": null,
    "from": "2026-11-01",
    "to": "2026-11-10",
    "product_id": null,
    "category_id": null,
    "channel": null,
    "channel_applies": false
  },
  "items": [
    {
      "coupon_id": "00000000-0000-4000-8000-000000000010",
      "code": "EID10",
      "times_used": 2,
      "total_discount": 200,
      "total_sales": 1940
    }
  ],
  "times_used": 2,
  "total_discount": 200,
  "total_sales": 1940
}
```

`total_sales` is the sum of `orders.total` for those uses (after the coupon, including delivery). The workbook columns are Code, Times used, Total discount, Total sales, plus a Total row.

## `admin/delivery`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/delivery` | any signed-in staff | — | `DeliveryRatesRead` |
| PATCH | `/api/v1/admin/delivery` | admin (editor, superadmin) | `DeliveryRatesUpdate` | `DeliveryRatesRead` |

## `admin/pricing`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pricing` | any signed-in staff | — | `PricingSettingsRead` |
| PUT | `/api/v1/admin/pricing` | admin (editor, superadmin) | `PricingSettingsUpdate` | `PricingSettingsRead` |

Body/response: `{"tiers_enabled": true, "max_discount_percent": 90, "max_quantity_per_order": 10, "tiers": [{"min_quantity": 2, "extra_percent": 0.25}, ...]}`. `max_quantity_per_order` is 1–1000 (422 otherwise); omitted on `PUT` = keep the stored value. Percents 0–99.99 (two decimals), `min_quantity` 2–1000, at most 20 tiers, no duplicate quantities (422). `Cache-Control: no-store`.

## `admin/coupons`

Viewer can read. Create, update, activate, and deactivate need editor or above. Anonymous is 401. A viewer write is 403. Every route is `Cache-Control: no-store`. A successful write is an `ADMIN_WRITE` audit row. There is no delete: turn the coupon off. A coupon that has been redeemed cannot be removed.

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/coupons` | any signed-in staff | — | `CouponList` |
| POST | `/api/v1/admin/coupons` | editor, superadmin | `CouponWrite` | `CouponRead` (201) |
| GET | `/api/v1/admin/coupons/{id}` | any signed-in staff | — | `CouponRead` |
| PATCH | `/api/v1/admin/coupons/{id}` | editor, superadmin | `CouponUpdate` | `CouponRead` |
| POST | `/api/v1/admin/coupons/{id}/activate` | editor, superadmin | — | `CouponRead` |
| POST | `/api/v1/admin/coupons/{id}/deactivate` | editor, superadmin | — | `CouponRead` |
| GET | `/api/v1/admin/coupons/{id}/redemptions` | any signed-in staff | — | `CouponRedemptionList` |

List query: `q` (code, case-insensitive), `status` (`active`, `inactive`, `expired`, `scheduled`), `page` (1–10000, default 1), `page_size` (1–100, default 20). Response `{ items, total, page, page_size, pages }`.

`status` is derived, in this order: `inactive` when `is_active` is false; `scheduled` when `starts_at` is in the future; `expired` when `ends_at` is in the past; otherwise `active`. A null start counts as already started. A null end does not expire.

Redemptions query: `page` (default 1), `page_size` (default 20, max 100). Newest first. Cancelled rows stay in the list and do not add to `used_count`.

`CouponWrite` (unknown fields 422):

```json
{
  "code": "EID10",
  "discount_type": "percent",
  "value": 10,
  "max_discount": 500,
  "min_order_amount": 1000,
  "starts_at": "2026-06-01T00:00:00",
  "ends_at": "2026-06-30T23:59:00",
  "usage_limit_total": 100,
  "usage_limit_per_phone": 1,
  "first_order_only": false,
  "product_ids": [],
  "category_ids": [],
  "free_delivery": false,
  "is_active": true
}
```

`CouponUpdate` is the same fields, all optional. Omitted fields stay. `product_ids: []` or `category_ids: []` clears that list. `max_discount: null` clears the cap.

Code rules: stored uppercase, unique case-insensitively, 3–32 of `A–Z`, `0–9`, `-`, `_`. The admin UI generates codes; this API only checks the shape. A duplicate is 409 `{ "error": { "code": "conflict", "message": "এই কুপন কোডটি আগে থেকেই আছে।", "details": null } }`.

`discount_type` is `percent` or `fixed`. Percent `value` is 0–100 with at most two decimals. Fixed `value` is whole taka. `max_discount` is only for percent, and at least 1 when set. `value` 0 is allowed only when `free_delivery` is true. Limits, when set, are at least 1. `ends_at` cannot be before `starts_at`. A datetime with no timezone is Asia/Dhaka. A datetime with an offset is that instant. The response returns the UTC instant. Empty `product_ids` and `category_ids` mean the whole cart. A listed category includes its descendants. Unknown product or category ids are 422.

`CouponRead`:

```json
{
  "id": "00000000-0000-4000-8000-000000000010",
  "code": "EID10",
  "discount_type": "percent",
  "value": 10,
  "max_discount": 500,
  "min_order_amount": 1000,
  "starts_at": "2026-05-31T18:00:00Z",
  "ends_at": "2026-06-30T17:59:00Z",
  "usage_limit_total": 100,
  "usage_limit_per_phone": 1,
  "first_order_only": false,
  "product_ids": [],
  "category_ids": [],
  "free_delivery": false,
  "is_active": true,
  "status": "scheduled",
  "used_count": 0,
  "created_by": "00000000-0000-4000-8000-000000000001",
  "created_at": "2026-11-10T15:00:00Z",
  "updated_at": "2026-11-10T15:00:00Z"
}
```

`used_count` is the number of redemptions with `cancelled_at` null. `created_by` is the admin user id, or null. `value` is a JSON number.

A redemption item: `{ id, coupon_id, order_id, order_number, phone, discount_amount, status, cancelled_at, created_at }`. `status` is `active` or `cancelled`. `phone` is `01XXXXXXXXX`.

Product admin create/update also take `regular_price`, `base_discount_percent`, `tier_mode` (`global`/`custom`) and `tiers`; `AdminProductRead` returns them. `GET /products/by-slug/{slug}` and `/products/{id}` return `pricing` (`regular_price`, `selling_price`, `base_discount_percent`, `max_discount_percent`, `tiers` in force). `max_order_quantity` on a product: `null` = store-wide limit, 1–1000 = custom limit. Public detail `max_per_order`, each `variants[].max_quantity` and each cart line's `max_quantity` = min(effective limit, stock). Cart add/update and order create return 422 "এই পণ্যটি এক অর্ডারে সর্বোচ্চ Nটি নেওয়া যাবে।" above the limit. Cart and quote lines return `regular_price`, `base_discount_percent`, `quantity_discount_percent`, `total_discount_percent`; admin order items return the stored snapshot.

## `admin/inventory`

Staff inventory. `viewer` can read. Writes need `editor` or `superadmin`. Every route is `Cache-Control: no-store`. `unit_cost` and `cost_price` appear only here and on the admin product API, never on a public route. Lists use `page` and `page_size` and return `{items, total, page, page_size, pages}`.

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/inventory/suppliers` | any signed-in staff | — | `Page[SupplierRead]` |
| POST | `/api/v1/admin/inventory/suppliers` | admin (editor, superadmin) | `SupplierCreate` | `SupplierRead` |
| GET | `/api/v1/admin/inventory/suppliers/{supplier_id}` | any signed-in staff | — | `SupplierRead` |
| PATCH | `/api/v1/admin/inventory/suppliers/{supplier_id}` | admin (editor, superadmin) | `SupplierUpdate` | `SupplierRead` |
| GET | `/api/v1/admin/inventory/suppliers/{supplier_id}/delete-impact` | superadmin | — | `SupplierDeleteImpact` |
| DELETE | `/api/v1/admin/inventory/suppliers/{supplier_id}` | superadmin | optional `SupplierDeleteRequest` | `SupplierDeleteResult` |
| GET | `/api/v1/admin/inventory/purchases` | any signed-in staff | — | `Page[PurchaseRead]` |
| POST | `/api/v1/admin/inventory/purchases` | admin (editor, superadmin) | `PurchaseCreate` | `PurchaseRead` |
| GET | `/api/v1/admin/inventory/purchases/{purchase_id}` | any signed-in staff | — | `PurchaseRead` |
| GET | `/api/v1/admin/inventory/movements` | any signed-in staff | — | `Page[MovementRead]` |
| POST | `/api/v1/admin/inventory/adjustments` | admin (editor, superadmin) | `AdjustmentCreate` | `MovementRead` |
| POST | `/api/v1/admin/inventory/opening-stock` | admin (editor, superadmin) | — | `OpeningStockResult` |
| GET | `/api/v1/admin/inventory/exports/{kind}` | any signed-in staff | — | `.xlsx` file |
| GET | `/api/v1/admin/inventory/imports/templates/{kind}` | any signed-in staff | — | `.xlsx` template |
| POST | `/api/v1/admin/inventory/imports/preview` | any signed-in staff | multipart | `ImportPreview` |
| POST | `/api/v1/admin/inventory/imports/confirm` | admin (editor, superadmin) | multipart | `ImportResult` |

- Supplier queries: `q` (name contains), `page`, `page_size`.
- Purchase queries: `supplier_id`, `date_from`, `date_to` (inclusive dates), `page`, `page_size`.
- Movement queries: `product_id`, `movement_type` (`opening`, `purchase`, `sale`, `return`, `cancel`, `adjustment`), `date_from`, `date_to`, `page`, `page_size`. `date_from` after `date_to` is 422.
- `SupplierCreate`: `name` (required), `phone`, `address`, `note`.
- `PurchaseCreate`: `supplier_id`, `purchased_on` (`YYYY-MM-DD`), `invoice_no`, `note`, `items` (1–100 of `product_id`, optional `variant_id`, `quantity` ≥ 1, `unit_cost` ≥ 0). Saving increases stock and sets `cost_price` to the weighted average. See BUSINESS_LOGIC.md.
- `AdjustmentCreate`: `product_id`, optional `variant_id`, `quantity` (non-zero signed difference), `reason` (required). Editor or above.
- `OpeningStockResult`: `created`, `already_recorded`, `untracked`. Does not change stock. The same action from the shell is `python -m scripts.opening_stock`.
- Export `kind`: `products`, `purchases`, `movements`. Optional `date_from` and `date_to`. The body is an `.xlsx` download.
- Import `kind` for the template path, and form field `import_type` for preview and confirm: `purchases`, `opening`, `stock_count`, `cost_price`.
- Preview and confirm send multipart `file` plus `import_type`. Confirm also accepts `confirm_duplicate` (`true` / `false`, default false). Preview writes nothing. Confirm saves every valid row in one transaction and skips invalid rows. A file whose every row is invalid is 422 and saves nothing. The same file bytes imported again are 409 until `confirm_duplicate` is true. Non-`.xlsx` files, files over 2 MB, and sheets over 2,000 data rows are 422.
- Preview `rows[]`: `row` (sheet row number), `valid`, `action`, `errors` (what is wrong, empty when valid), `summary`.
- There is no route to update or delete a movement, a purchase, or a purchase line.

## `admin/home/banner`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/banner` | admin (editor, superadmin) | — | `HomeBannerRead` |
| PATCH | `/api/v1/admin/home/banner` | admin (editor, superadmin) | `HomeBannerUpdate` | `HomeBannerRead` |
| GET | `/api/v1/admin/home/banner/slides` | admin (editor, superadmin) | — | `Page[BannerSlideAdmin]` |
| POST | `/api/v1/admin/home/banner/slides` | admin (editor, superadmin) | multipart form | `BannerSlideAdmin` |
| DELETE | `/api/v1/admin/home/banner/slides/{slide_id}` | admin (editor, superadmin) | — | `Message` |
| GET | `/api/v1/admin/home/banner/slides/{slide_id}` | admin (editor, superadmin) | — | `BannerSlideAdmin` |
| PATCH | `/api/v1/admin/home/banner/slides/{slide_id}` | admin (editor, superadmin) | multipart form | `BannerSlideAdmin` |
| POST | `/api/v1/admin/home/banner/slides/{slide_id}/move` | admin (editor, superadmin) | `BannerSlideMove` | `BannerSlideAdmin` |

## `admin/home/categories`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/categories` | admin (editor, superadmin) | — | `CategoryAdmin` |
| PATCH | `/api/v1/admin/home/categories` | admin (editor, superadmin) | `CategoryHeadingUpdate` | `CategoryAdmin` |
| POST | `/api/v1/admin/home/categories/tiles` | admin (editor, superadmin) | multipart form | `CategoryTileRead` |
| PUT | `/api/v1/admin/home/categories/tiles/order` | admin (editor, superadmin) | `CategoryReorder` | `CategoryAdmin` |
| DELETE | `/api/v1/admin/home/categories/tiles/{tile_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/home/categories/tiles/{tile_id}` | admin (editor, superadmin) | multipart form | `CategoryTileRead` |

## `admin/home/faq`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/faq` | admin (editor, superadmin) | — | `FaqAdmin` |
| PATCH | `/api/v1/admin/home/faq` | admin (editor, superadmin) | `FaqCopyUpdate` | `FaqAdmin` |
| POST | `/api/v1/admin/home/faq/items` | admin (editor, superadmin) | `FaqItemWrite` | `FaqItemRead` |
| PUT | `/api/v1/admin/home/faq/items/order` | admin (editor, superadmin) | `FaqReorder` | `FaqAdmin` |
| DELETE | `/api/v1/admin/home/faq/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/home/faq/items/{item_id}` | admin (editor, superadmin) | `FaqItemUpdate` | `FaqItemRead` |

## `admin/home/featured`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/featured` | admin (editor, superadmin) | — | `FeaturedAdmin` |
| PATCH | `/api/v1/admin/home/featured` | admin (editor, superadmin) | `FeaturedCopyUpdate` | `FeaturedAdmin` |
| POST | `/api/v1/admin/home/featured/items` | admin (editor, superadmin) | `FeaturedItemWrite` | `FeaturedItemRead` |
| PUT | `/api/v1/admin/home/featured/items/order` | admin (editor, superadmin) | `FeaturedReorder` | `FeaturedAdmin` |
| DELETE | `/api/v1/admin/home/featured/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/home/featured/items/{item_id}` | admin (editor, superadmin) | `FeaturedItemWrite` | `FeaturedItemRead` |

## `admin/home/newsletter`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/newsletter` | admin (editor, superadmin) | — | `NewsletterAdmin` |
| PATCH | `/api/v1/admin/home/newsletter` | admin (editor, superadmin) | `NewsletterCopyUpdate` | `NewsletterAdmin` |
| POST | `/api/v1/admin/home/newsletter/perks` | admin (editor, superadmin) | `NewsletterPerkWrite` | `NewsletterPerkRead` |
| PUT | `/api/v1/admin/home/newsletter/perks/order` | admin (editor, superadmin) | `NewsletterReorder` | `NewsletterAdmin` |
| DELETE | `/api/v1/admin/home/newsletter/perks/{perk_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/home/newsletter/perks/{perk_id}` | admin (editor, superadmin) | `NewsletterPerkUpdate` | `NewsletterPerkRead` |

## `admin/home/media`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/media` | admin (editor, superadmin) | — | `MediaAdmin` |
| PUT | `/api/v1/admin/home/media` | admin (editor, superadmin) | `MediaWrite` | `MediaAdmin` |
| POST | `/api/v1/admin/home/media/image` | admin (editor, superadmin) | multipart form (`image`) | `MediaUploaded` |
| POST | `/api/v1/admin/home/media/video` | admin (editor, superadmin) | multipart form (`video`) | `MediaUploaded` |

## `admin/home/promo`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/promo` | admin (editor, superadmin) | — | `PromoAdmin` |
| PUT | `/api/v1/admin/home/promo` | admin (editor, superadmin) | `PromoWrite` | `PromoAdmin` |
| POST | `/api/v1/admin/home/promo/image` | admin (editor, superadmin) | multipart form | `ImageUploaded` |

## `admin/home/reviews`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/reviews` | admin (editor, superadmin) | — | `ReviewAdmin` |
| PATCH | `/api/v1/admin/home/reviews` | admin (editor, superadmin) | `ReviewCopyUpdate` | `ReviewAdmin` |
| POST | `/api/v1/admin/home/reviews/items` | admin (editor, superadmin) | multipart form | `ReviewItemRead` |
| PUT | `/api/v1/admin/home/reviews/items/order` | admin (editor, superadmin) | `ReviewReorder` | `ReviewAdmin` |
| DELETE | `/api/v1/admin/home/reviews/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/home/reviews/items/{item_id}` | admin (editor, superadmin) | multipart form | `ReviewItemRead` |

## `admin/home/showcase`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/showcase` | admin (editor, superadmin) | — | `ShowcaseAdmin` |
| PATCH | `/api/v1/admin/home/showcase/rows/{key}` | admin (editor, superadmin) | `ShowcaseRowUpdate` | `ShowcaseAdmin` |
| POST | `/api/v1/admin/home/showcase/rows/{key}/items` | admin (editor, superadmin) | `ShowcaseItemWrite` | `ShowcaseItemRead` |
| PUT | `/api/v1/admin/home/showcase/rows/{key}/items/order` | admin (editor, superadmin) | `ShowcaseReorder` | `ShowcaseAdmin` |
| DELETE | `/api/v1/admin/home/showcase/rows/{key}/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/home/showcase/rows/{key}/items/{item_id}` | admin (editor, superadmin) | `ShowcaseItemWrite` | `ShowcaseItemRead` |

`ShowcaseRowAdmin.choices` is every published product (any category). Item writes reject a hidden product with 422 "Choose a published product".

## `admin/home/trust`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/home/trust` | admin (editor, superadmin) | — | `list` |
| POST | `/api/v1/admin/home/trust` | admin (editor, superadmin) | `TrustItemWrite` | `TrustItemRead` |
| PUT | `/api/v1/admin/home/trust/order` | admin (editor, superadmin) | `TrustReorder` | `list` |
| DELETE | `/api/v1/admin/home/trust/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/home/trust/{item_id}` | admin (editor, superadmin) | `TrustItemUpdate` | `TrustItemRead` |

## `admin/inquiries`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/inquiries` | admin (editor, superadmin) | — | `InquiryList` |
| GET | `/api/v1/admin/inquiries/counts` | admin (editor, superadmin) | — | `InquiryCounts` |
| DELETE | `/api/v1/admin/inquiries/{inquiry_id}` | admin (editor, superadmin) | — | 204 No Content |
| GET | `/api/v1/admin/inquiries/{inquiry_id}` | admin (editor, superadmin) | — | `InquiryAdmin` |
| PATCH | `/api/v1/admin/inquiries/{inquiry_id}` | admin (editor, superadmin) | `InquiryUpdate` | `InquiryAdmin` |

## `admin/orders`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/orders/new` | any signed-in staff | — | `NewOrderFeed` |
| GET | `/api/v1/admin/orders` | admin (editor, superadmin) | — | `AdminOrderList` |
| GET | `/api/v1/admin/orders/{order_id}/delete-impact` | superadmin | — | `OrderDeleteImpact` |
| DELETE | `/api/v1/admin/orders/{order_id}` | superadmin | `OrderDeleteRequest` | `OrderDeleteResult` |
| GET | `/api/v1/admin/orders/{order_id}` | admin (editor, superadmin) | — | `OrderRead` |
| PATCH | `/api/v1/admin/orders/{order_id}` | admin (editor, superadmin) | `OrderUpdate` | `OrderRead` |
| POST | `/api/v1/admin/orders/{order_id}/payments` | admin (editor, superadmin) | `OrderPaymentCreate` | `OrderRead` |

`GET /api/v1/admin/orders/new` is a cursor feed for polling, not a page. `Cache-Control: no-store`. Anonymous, or a bearer token that is not a live staff session, is 401. A viewer is allowed here and is still 403 on the editor list.

Query: `since` (optional ISO-8601; a value with no timezone is UTC) and `limit` (integer 1–50, default 20). `limit` outside that range is 422.

The server reads `now` (UTC) first. Rows are `created_at > since` and `created_at <= now`, newest first (`created_at`, then `id`). With no `since`, `since` is `now` minus 24 hours. The next poll should send this response's `now` as `since`, so a row is not returned twice and a row created after `now` shows up on the next poll.

```json
{
  "now": "2026-11-10T12:00:00+00:00",
  "items": [
    {
      "id": "00000000-0000-4000-8000-000000000001",
      "number": "IM-AB12CD34",
      "customer_name": "Rina Akter",
      "total": 1570,
      "payment_method": "cod",
      "created_at": "2026-11-10T11:55:00+00:00"
    }
  ]
}
```

`payment_method` is the stored value: `cod`, `bangla_qr`, or an offline method (`cash`, `bkash`, `nagad`, `card`, `due`). `total` is the order total in whole taka. The select list is only these columns. `ix_orders_created_at` (migration 0005) supports the filter.

`OrderRead` includes `delivered_at` and `returned_at` (ISO datetime or `null`). They are set the first time the status becomes `delivered` or `returned` and are not replaced later. `PublicOrderRead` (order lookup) does not include them. `POST /orders` returns them as `null` on a new order. `OrderRead` also includes `order_number` (the same value as `number`) and `analytics_event_id` (`purchase_` plus that number). Those two fields are derived. They do not cause a Meta call on admin reads or status updates.

`POST /api/v1/orders` still returns `OrderRead`, and it omits the staff fields: `origin`, `call_status`, `printed_at`, `ordered_at`, `manual_discount`, `paid_amount`, `payment_status`, `customer_history`, `duplicate_warning`, `activity`. A public status can be `packed`.

### Status

`new` → `confirmed` → `packed` → `shipped` → `delivered`, plus `cancelled` and `returned`.

| From | Allowed |
| --- | --- |
| `new` | `confirmed`, `cancelled` |
| `confirmed` | `packed`, `cancelled` |
| `packed` | `shipped`, `cancelled` |
| `shipped` | `delivered`, `returned` |
| `delivered` | `returned` |
| `cancelled`, `returned` | none |

`confirmed` is the ready-to-pack queue. There is no extra status for that queue. Existing rows are not rewritten. An order that was already `confirmed` must be packed before it can ship. An illegal move is 409 `conflict`. The message is `Cannot change an order from {current} to {target}. Allowed: {allowed}`. A concurrent change is 409 `conflict` with "This order was changed by someone else. Reload and try again."

`orders.source` stays `cart` or `direct`. Online versus offline is `orders.origin` (`online` or `offline`). `orders.channel` stays `website` on checkout and is `offline` on a counter order.

### List

`GET /api/v1/admin/orders`. Editor or superadmin. Viewer is 403. Anonymous is 401. `Cache-Control: no-store`.

Query: `page` (1–10000), `page_size` (1–50, default 10), `q` (order number, name, phone, address, or line title), `status`, `scope` (`all` or `transit`), `sort` (`newest`, `oldest`, `high`, `low`), `origin` (`online` or `offline`), `payment_method`, `payment_status` (`unpaid`, `partial`, `paid`), `call_status` (`not_called`, `confirmed`, `no_answer`, `fake`), `courier` (case-insensitive, `%` and `_` are escaped), `date_from`, `date_to` (`YYYY-MM-DD`, Asia/Dhaka, inclusive). `date_from` after `date_to`, or a span longer than 366 days, is 422. The date filter uses `ordered_at` when set, otherwise `created_at`. `scope=transit` is `confirmed`, `packed`, and `shipped`. A page past the end returns `items: []` and the same meta.

```json
{
  "items": [],
  "total": 0,
  "page": 1,
  "page_size": 10,
  "pages": 0,
  "metrics": {
    "orders": 0,
    "new": 0,
    "confirmed": 0,
    "packed": 0,
    "shipped": 0,
    "delivered": 0,
    "cancelled": 0,
    "returned": 0,
    "in_transit": 0,
    "revenue": 0
  },
  "status_counts": {
    "new": 0,
    "confirmed": 0,
    "packed": 0,
    "shipped": 0,
    "delivered": 0,
    "cancelled": 0,
    "returned": 0
  }
}
```

`metrics` is the whole table and ignores the query. `in_transit` is confirmed + packed + shipped. `revenue` excludes cancelled and returned. `status_counts` uses every filter except `status` and `scope`, so the status tabs stay filled. Each item is an `OrderRead` without `activity` (that list is on the detail). `customer_history` and `duplicate_warning` are filled for the page.

### Detail and update

`GET /api/v1/admin/orders/{order_id}` returns `OrderRead` plus `activity` (newest 100). A missing id is 404 `not_found` with "Order not found". A non-UUID is 422.

`OrderRead` adds, on top of the checkout fields: `origin`, `call_status`, `payment_status`, `manual_discount`, `paid_amount`, `printed_at`, `ordered_at`, `customer_history`, `duplicate_warning`, `activity`, `next_statuses`.

```json
{
  "customer_history": {
    "phone": "01800000000",
    "total_orders": 2,
    "delivered": 1,
    "returned_cancelled": 0
  },
  "duplicate_warning": true,
  "activity": [
    {
      "id": "00000000-0000-4000-8000-000000000002",
      "actor_user_id": "00000000-0000-4000-8000-000000000003",
      "actor_name": "Implesia Mart Admin",
      "action": "status_changed",
      "summary": "Status new to confirmed",
      "detail": { "from": "new", "to": "confirmed" },
      "created_at": "2026-11-16T09:00:00+00:00"
    }
  ]
}
```

`PATCH` body is `OrderUpdate` (`extra` forbidden). At least one of `status`, `call_status`, `courier_name`, `tracking_number`, `notes`. Empty object is 422. Courier and tracking are stripped strings, max 120. Notes max 500. Optional `notify_customer` (bool, default `true`) and `notification_language` (`"bn"` or `"en"`, default `"bn"`) control in-app customer notifications when `status` changes.

`PUT /api/v1/admin/orders/{order_id}/items` replaces the lines while status is `new`. After that, 422 "Items can be edited only while the order is new". Body:

```json
{
  "items": [
    { "product_id": "…", "variant_id": null, "quantity": 1, "unit_price": 400 }
  ],
  "manual_discount": 100,
  "delivery_charge": 80
}
```

`items` is required, 1–12 lines. `manual_discount` and `delivery_charge` are optional; omit them to keep the current values. Omit `unit_price` to reprice from the catalog. The response is the updated `OrderRead`. Stock moves with the quantity change. A removed product is 422 "A product on this order was removed". A discount larger than the merchandise is 422 "Discount is larger than the merchandise total". A collected amount above the new total is 422 "Paid amount is larger than the new total".

### Overview

`GET /api/v1/admin/orders/overview`. Editor or superadmin.

`today`, `week` (Monday through today), and `month` (the 1st through today) are Asia/Dhaka, half-open through tomorrow 00:00. Each is `{ "orders", "revenue" }`. Order counts include every status. Revenue skips cancelled and returned. The date is `ordered_at` when set, otherwise `created_at`.

`pending_confirm` is the current count of `new`. `ready_to_pack` is the current count of `confirmed`. `shipped` is the current count of `shipped`. These are not limited to the period.

`return_rate_percent` is returned ÷ (delivered + returned) × 100, two decimals, or `null` when that denominator is 0. `cancel_rate_percent` is cancelled ÷ every order × 100, or `null` when there are no orders. Both are all-time.

`origins` always has `online` and `offline`, each `{ "origin", "orders", "revenue" }`. Revenue there also skips cancelled and returned. `status_counts` always has all seven keys. `recent` is up to 8 orders, newest `created_at` first: `id`, `number`, `status`, `origin`, `total`, `customer_name`, `phone`, `created_at`, `ordered_at`.

### Customers

`GET /api/v1/admin/orders/customers?q=`. `q` is required, 2–80 characters. Matches name or phone. A value that is a Bangladesh mobile also matches the stored `01XXXXXXXXX` form. Up to 20 rows, one per phone, latest order first.

```json
{
  "items": [
    {
      "phone": "01800000000",
      "customer_name": "Karim Uddin",
      "email": "",
      "district": "Dhaka",
      "area": "Gulshan",
      "address": "House 4, Road 12, Gulshan",
      "orders": 2,
      "last_ordered_at": "2026-11-16T09:00:00+00:00"
    }
  ]
}
```

### Offline create

`POST /api/v1/admin/orders/offline`. 201 `OrderRead`. Header `Idempotency-Key` is required (same shape as checkout). The same key from the same staff user returns the original order and does not take stock again. A key already used by someone else is 409.

```json
{
  "customer_name": "Karim Uddin",
  "phone": "01800000000",
  "email": "",
  "district": "Dhaka",
  "area": "Gulshan",
  "address": "House 4, Road 12, Gulshan",
  "notes": "Counter sale",
  "items": [
    { "product_id": "…", "quantity": 2, "unit_price": 500 }
  ],
  "manual_discount": 100,
  "delivery_charge": 80,
  "payment_method": "cash",
  "paid_amount": 200,
  "payment_reference": "",
  "order_date": "2026-11-16",
  "initial_status": "new",
  "mark_delivered": false
}
```

`payment_method` is `cash`, `bkash`, `nagad`, `card`, or `due`. Unknown fields are 422. `order_date` must be from 2020-01-01 through today in Asia/Dhaka; omit it to use now. `initial_status` (`"new"`, `"confirmed"`, or `"delivered"`, default `"new"`) or `mark_delivered: true` lets walk-in counter sales start as `delivered` immediately, setting `delivered_at = ordered_at` so backdated counter sales land on the exact business date in all reports. Omit `delivery_charge` to use the zone fee. A closed zone with no charge is 422 "Delivery is not available for this area". A charge of 0 is allowed. Omit `unit_price` to use the current price. The server computes `subtotal`, `shipping`, `total`, `paid_amount`, and `due_amount`. Client totals are not accepted. Not enough stock is 422 with the existing Bengali stock message, and nothing is saved. `paid_amount` above the total is 422 "Paid amount cannot be larger than the order total".

The order is `origin: "offline"`, `source: "direct"`, `channel` stored as `offline`, and automatically links `user_id` if a registered customer matches `phone`. Stock is deducted and `unit_cost` is snapshotted like checkout (`variant.cost_price` if set, else `product.cost_price`). No Meta Purchase, no Telegram new-order message, no cancel Telegram if it is later cancelled, and no GA event from the server. Do not fire the browser Purchase event for `origin: "offline"`.

### Payments

- `POST /api/v1/admin/orders/{order_id}/payments` (`OrderPaymentCreate`: `amount > 0`, optional `payment_method`, `payment_reference`, `note`): increments `paid_amount`, recomputes `due_amount = total - paid_amount`, logs a `payment_updated` activity row, and returns `OrderRead`. Rejects cancelled/returned orders or overpayments with 422.
- `PATCH /api/v1/admin/orders/{order_id}` (`OrderUpdate`): also accepts optional `paid_amount` (`0 <= paid_amount <= total`) and `payment_reference`, recomputing `due_amount` and logging `payment_updated`.

### Bulk, pack, and print

| Method | Path | Body | Response |
| --- | --- | --- | --- |
| GET | `/api/v1/admin/orders/ready-to-pack` | — | `AdminOrderList` |
| POST | `/api/v1/admin/orders/bulk-status` | `BulkStatusRequest` | `BulkStatusResult` |
| POST | `/api/v1/admin/orders/printed` | `OrderIdList` | `PrintedResult` |
| POST | `/api/v1/admin/orders/print-data` | `OrderIdList` | `PrintData` |

Ready to pack is the list endpoint with `status` forced to `confirmed`. The other query params still apply.

`BulkStatusRequest`: `{ "status": "packed", "ids": ["…"], "notify_customer": true, "notification_language": "bn" }`. 1–100 ids, duplicates dropped. `notify_customer` (default `true`) and `notification_language` (default `"bn"`) are optional and trigger in-app customer notifications for orders whose status changed. The HTTP status is 200 even when some ids fail. One failure does not undo the others.

```json
{
  "results": [
    { "id": "…", "ok": true, "status": "packed", "error": null },
    { "id": "…", "ok": false, "status": null, "error": "Order not found" }
  ]
}
```

An unknown id is a per-order error, not a 404 for the batch. Cancel and return in the batch restore stock. Cancel gives the coupon use back. Return keeps it. An online cancel can still send the Telegram cancel alert. An offline cancel does not.

`OrderIdList`: `{ "ids": ["…"] }`, 1–100, duplicates dropped.

`POST /printed` sets `printed_at` to now and appends an activity row `printed`. A missing id is listed in `missing` and is not a 404. Reprint is allowed.

```json
{ "printed": ["…"], "missing": ["…"] }
```

`POST /print-data` does not mark anything printed. Missing ids are listed. Each order includes the invoice id, customer, courier, tracking, items, totals, `paid_amount`, `due_amount`, and `payment_status` so the admin UI can render an invoice or a label. Totals are the stored order totals. This route does not write them.

`invoice_id` is `INV-` plus the eight hex characters of `number` (`IM-AB12CD34` → `INV-AB12CD34`). `order_number` is the same string as `number`. There is no invoice sequence and no new column.

`estimated_delivery_date` is a `YYYY-MM-DD` date, computed when this route is read. It is not stored. The order date is `ordered_at` in Asia/Dhaka when that is set, otherwise `created_at` in Asia/Dhaka. Inside Dhaka and Dhaka-suburban add `DELIVERY_DAYS_INSIDE_DHAKA` (default 2). Outside Dhaka adds `DELIVERY_DAYS_OUTSIDE_DHAKA` (default 5). Changing those settings changes the printed date on the next read, including for old orders. It does not change `created_at`, `ordered_at`, or any money column.

`email` is `""` when the order has none. `full_address` is `address`, `area`, and `district` joined with `", "`, skipping blanks. The three parts are still returned on their own.

Each item: `title` is the product name, `variant_label` is the option labels joined with `" / "` (`""` when there are none), `sku` is the snapshotted SKU, `product_id_short` is the first 8 hex characters of the product UUID (`""` when the product was deleted), then `quantity`, `unit_price`, and `line_total`. `selection` is still the option list.

```json
{
  "orders": [
    {
      "id": "…",
      "invoice_id": "INV-AB12CD34",
      "number": "IM-AB12CD34",
      "order_number": "IM-AB12CD34",
      "status": "confirmed",
      "origin": "offline",
      "ordered_at": "2026-11-16T00:00:00+06:00",
      "created_at": "2026-11-16T09:00:00+00:00",
      "estimated_delivery_date": "2026-11-18",
      "customer_name": "Karim Uddin",
      "phone": "01800000000",
      "email": "",
      "district": "Dhaka",
      "area": "Gulshan",
      "address": "House 4, Road 12, Gulshan",
      "full_address": "House 4, Road 12, Gulshan, Gulshan, Dhaka",
      "notes": "Counter sale",
      "courier_name": "Pathao",
      "tracking_number": "TRK-1",
      "payment_method": "cash",
      "payment_status": "partial",
      "subtotal": 1000,
      "manual_discount": 100,
      "coupon_discount": null,
      "shipping": 80,
      "total": 980,
      "paid_amount": 200,
      "due_amount": 780,
      "items": [
        {
          "title": "Counter lamp",
          "variant_label": "",
          "sku": "",
          "product_id_short": "123e4567",
          "quantity": 2,
          "unit_price": 500,
          "line_total": 1000,
          "selection": []
        }
      ]
    }
  ],
  "missing": []
}
```

Writes on this router use the product-write rate limit and return 429 `rate_limited` when it is exceeded. Errors use `{ "error": { "code", "message", "details" } }`.

## `admin/customers`

Own-site history for one phone, plus a cached courier fraud check. `Cache-Control: no-store`. Orders module **read**, with `viewer_read` so a built-in viewer at `read_only` can open both routes. That is not the order-list check: `GET /api/v1/admin/orders` stays 403 for that viewer. Anonymous is 401. A customer is 403. A viewer or editor passes while that role's orders access is read or higher, and is 403 when orders access is `none`. Superadmin always passes. Other admin writes stay 403 for a `read_only` viewer.

| Method | Path | Access | Response |
| --- | --- | --- | --- |
| GET | `/api/v1/admin/customers/report?phone=` | orders read | `CustomerReport` |
| POST | `/api/v1/admin/customers/report/courier-check?phone=` | orders read | `CourierCheck` |

`phone` is required, 1–40 characters. It is normalized to `01XXXXXXXXX`. `+880` and `880` are accepted, as are spaces, dashes, dots, brackets, and Bengali digits. An invalid phone is 422 `validation_error`.

`GET` never calls a courier. `courier_check` is built from `courier_check_results` only.

```json
{
  "phone": "01755550101",
  "customer": { "id": "…", "name": "Amina Khatun", "email": "amina@example.com" },
  "summary": {
    "total_orders": 8,
    "by_status": {
      "new": 1, "confirmed": 1, "packed": 1, "shipped": 1,
      "delivered": 2, "cancelled": 1, "returned": 1
    },
    "delivered_count": 2,
    "cancelled_count": 1,
    "returned_count": 1,
    "success_rate": 0.5,
    "total_spent": 2000,
    "first_order_at": "2026-01-01T00:00:00Z",
    "last_order_at": "2026-01-08T00:00:00Z",
    "online_count": 5,
    "offline_count": 3
  },
  "orders": [
    {
      "id": "…",
      "number": "IM-RPT-8",
      "status": "shipped",
      "origin": "online",
      "total": 400,
      "created_at": "2026-01-08T00:00:00Z",
      "tracking_number": "TRK-NEW"
    }
  ],
  "courier_check": {
    "enabled": false,
    "checked_at": null,
    "stale": false,
    "totals": {
      "total_parcels": 0,
      "delivered": 0,
      "returned_or_cancelled": 0,
      "success_rate": null
    },
    "risk_level": "unknown",
    "providers": [
      {
        "provider": "steadfast",
        "status": "not_configured",
        "total_parcels": null,
        "delivered": null,
        "returned_or_cancelled": null,
        "success_rate": null,
        "error_message": null
      }
    ]
  }
}
```

`customer` is null when no account has that phone. `name` is the account's full name. `success_rate` is `delivered / (delivered + cancelled + returned)` rounded to 4 decimals, or null when the denominator is 0. `total_spent` is the sum of stored order totals for `delivered` only. `orders` is newest `created_at` first, at most 50. The summary still counts every matching order. A query parameter named `total` is ignored.

`providers` is always `steadfast`, `pathao`, `redx`, `generic`, in that order. `status` is `not_configured`, `ok`, `error`, or `unverified`. Steadfast success is `ok`. Pathao, RedX, and the generic provider success is `unverified` because those fraud-check calls are not in a public API document. A configured provider with no cache row is `error` with `error_message` `No cached result`.

`POST` runs every configured provider in parallel when `COURIER_CHECK_ENABLED` is true, saves each result, and returns `courier_check` only (not the whole report). When the flag is false it returns the cached view and does not call out. The route is rate limited per staff account and per address (`RATE_LIMIT_COURIER_CHECK`, default 10/hour) and returns 429 `rate_limited`.

`risk_level` is `high` below 0.5, `medium` below 0.8, `low` at or above 0.8, and `unknown` when the combined rate is null. `COURIER_CHECK_RISK_HIGH_BELOW` and `COURIER_CHECK_RISK_MEDIUM_BELOW` override those ratios. `stale` is true when a configured provider has no row or the oldest cached row is older than `COURIER_CHECK_CACHE_HOURS` (default 24).

## `admin/pages/about`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pages/about/cta` | admin (editor, superadmin) | — | `CtaRead` |
| PATCH | `/api/v1/admin/pages/about/cta` | admin (editor, superadmin) | `CtaWrite` | `CtaRead` |
| GET | `/api/v1/admin/pages/about/dresses` | admin (editor, superadmin) | — | `list` |
| POST | `/api/v1/admin/pages/about/dresses` | admin (editor, superadmin) | multipart form | `DressRead` |
| PUT | `/api/v1/admin/pages/about/dresses/order` | admin (editor, superadmin) | `DressReorder` | `list` |
| DELETE | `/api/v1/admin/pages/about/dresses/{dress_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/about/dresses/{dress_id}` | admin (editor, superadmin) | multipart form | `DressRead` |
| GET | `/api/v1/admin/pages/about/hero` | admin (editor, superadmin) | — | `AboutHeroAdmin` |
| PUT | `/api/v1/admin/pages/about/hero` | admin (editor, superadmin) | multipart form | `AboutHeroAdmin` |
| GET | `/api/v1/admin/pages/about/mission` | admin (editor, superadmin) | — | `list` |
| PATCH | `/api/v1/admin/pages/about/mission/{card_key}` | admin (editor, superadmin) | `MissionCardWrite` | `MissionCardRead` |
| GET | `/api/v1/admin/pages/about/stats` | admin (editor, superadmin) | — | `list` |
| POST | `/api/v1/admin/pages/about/stats` | admin (editor, superadmin) | `StatItemWrite` | `StatItemRead` |
| PUT | `/api/v1/admin/pages/about/stats/order` | admin (editor, superadmin) | `StatReorder` | `list` |
| DELETE | `/api/v1/admin/pages/about/stats/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/about/stats/{item_id}` | admin (editor, superadmin) | `StatItemUpdate` | `StatItemRead` |
| GET | `/api/v1/admin/pages/about/steps` | admin (editor, superadmin) | — | `StepsAdmin` |
| PATCH | `/api/v1/admin/pages/about/steps` | admin (editor, superadmin) | `StepsCopyUpdate` | `StepsAdmin` |
| POST | `/api/v1/admin/pages/about/steps/items` | admin (editor, superadmin) | `StepItemWrite` | `StepItemRead` |
| PUT | `/api/v1/admin/pages/about/steps/items/order` | admin (editor, superadmin) | `StepReorder` | `StepsAdmin` |
| DELETE | `/api/v1/admin/pages/about/steps/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/about/steps/items/{item_id}` | admin (editor, superadmin) | `StepItemWrite` | `StepItemRead` |
| GET | `/api/v1/admin/pages/about/stories` | admin (editor, superadmin) | — | `list` |
| POST | `/api/v1/admin/pages/about/stories` | admin (editor, superadmin) | multipart form | `StoryRead` |
| PUT | `/api/v1/admin/pages/about/stories/order` | admin (editor, superadmin) | `StoryReorder` | `list` |
| DELETE | `/api/v1/admin/pages/about/stories/{story_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/about/stories/{story_id}` | admin (editor, superadmin) | multipart form | `StoryRead` |
| GET | `/api/v1/admin/pages/about/values` | admin (editor, superadmin) | — | `ValuesAdmin` |
| PATCH | `/api/v1/admin/pages/about/values` | admin (editor, superadmin) | `ValuesCopyUpdate` | `ValuesAdmin` |
| POST | `/api/v1/admin/pages/about/values/items` | admin (editor, superadmin) | `ValueItemWrite` | `ValueItemRead` |
| PUT | `/api/v1/admin/pages/about/values/items/order` | admin (editor, superadmin) | `ValueReorder` | `ValuesAdmin` |
| DELETE | `/api/v1/admin/pages/about/values/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/about/values/items/{item_id}` | admin (editor, superadmin) | `ValueItemWrite` | `ValueItemRead` |

## `admin/pages/blogs`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pages/blogs/categories` | admin (editor, superadmin) | — | `CategoriesAdmin` |
| PATCH | `/api/v1/admin/pages/blogs/categories` | admin (editor, superadmin) | `CategoriesWrite` | `CategoriesAdmin` |
| GET | `/api/v1/admin/pages/blogs/cta` | admin (editor, superadmin) | — | `CtaAdmin` |
| PATCH | `/api/v1/admin/pages/blogs/cta` | admin (editor, superadmin) | `CtaWrite` | `CtaAdmin` |
| GET | `/api/v1/admin/pages/blogs/hero` | admin (editor, superadmin) | — | `HeroAdmin` |
| PATCH | `/api/v1/admin/pages/blogs/hero` | admin (editor, superadmin) | `HeroWrite` | `HeroAdmin` |
| GET | `/api/v1/admin/pages/blogs/listing` | admin (editor, superadmin) | — | `ListingAdmin` |
| PATCH | `/api/v1/admin/pages/blogs/listing` | admin (editor, superadmin) | `ListingWrite` | `ListingAdmin` |
| GET | `/api/v1/admin/pages/blogs/posts` | admin (editor, superadmin) | — | `PostsAdmin` |
| POST | `/api/v1/admin/pages/blogs/posts` | admin (editor, superadmin) | `PostWrite` | `PostAdmin` |
| POST | `/api/v1/admin/pages/blogs/posts/cover` | admin (editor, superadmin) | multipart form | `CoverUploaded` |
| PUT | `/api/v1/admin/pages/blogs/posts/order` | admin (editor, superadmin) | `PostReorder` | `PostsAdmin` |
| DELETE | `/api/v1/admin/pages/blogs/posts/{post_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/blogs/posts/{post_id}` | admin (editor, superadmin) | `PostWrite` | `PostAdmin` |
| GET | `/api/v1/admin/pages/blogs/related` | admin (editor, superadmin) | — | `RelatedAdmin` |
| PATCH | `/api/v1/admin/pages/blogs/related` | admin (editor, superadmin) | `RelatedWrite` | `RelatedAdmin` |

## `admin/pages/contact`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pages/contact/details` | admin (editor, superadmin) | — | `DetailsAdmin` |
| PATCH | `/api/v1/admin/pages/contact/details` | admin (editor, superadmin) | `DetailsWrite` | `DetailsAdmin` |
| GET | `/api/v1/admin/pages/contact/faq` | admin (editor, superadmin) | — | `FaqAdmin` |
| PATCH | `/api/v1/admin/pages/contact/faq` | admin (editor, superadmin) | `FaqWrite` | `FaqAdmin` |
| GET | `/api/v1/admin/pages/contact/form` | admin (editor, superadmin) | — | `FormAdmin` |
| PATCH | `/api/v1/admin/pages/contact/form` | admin (editor, superadmin) | `FormWrite` | `FormAdmin` |
| GET | `/api/v1/admin/pages/contact/hero` | admin (editor, superadmin) | — | `HeroAdmin` |
| PATCH | `/api/v1/admin/pages/contact/hero` | admin (editor, superadmin) | `HeroWrite` | `HeroAdmin` |
| GET | `/api/v1/admin/pages/contact/support` | admin (editor, superadmin) | — | `SupportAdmin` |
| PATCH | `/api/v1/admin/pages/contact/support` | admin (editor, superadmin) | `SupportWrite` | `SupportAdmin` |

## `admin/pages/faqs`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pages/faqs/callout` | admin (editor, superadmin) | — | `CalloutAdmin` |
| PATCH | `/api/v1/admin/pages/faqs/callout` | admin (editor, superadmin) | `CalloutWrite` | `CalloutAdmin` |
| GET | `/api/v1/admin/pages/faqs/categories` | admin (editor, superadmin) | — | `CategoriesAdmin` |
| PATCH | `/api/v1/admin/pages/faqs/categories` | admin (editor, superadmin) | `CategoriesWrite` | `CategoriesAdmin` |
| GET | `/api/v1/admin/pages/faqs/help` | admin (editor, superadmin) | — | `HelpAdmin` |
| PATCH | `/api/v1/admin/pages/faqs/help` | admin (editor, superadmin) | `HelpWrite` | `HelpAdmin` |
| GET | `/api/v1/admin/pages/faqs/hero` | admin (editor, superadmin) | — | `HeroAdmin` |
| PATCH | `/api/v1/admin/pages/faqs/hero` | admin (editor, superadmin) | `HeroWrite` | `HeroAdmin` |
| GET | `/api/v1/admin/pages/faqs/items` | admin (editor, superadmin) | — | `ItemsAdmin` |
| POST | `/api/v1/admin/pages/faqs/items` | admin (editor, superadmin) | `ItemWrite` | `ItemRead` |
| PUT | `/api/v1/admin/pages/faqs/items/order` | admin (editor, superadmin) | `ItemReorder` | `ItemsAdmin` |
| DELETE | `/api/v1/admin/pages/faqs/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/faqs/items/{item_id}` | admin (editor, superadmin) | `ItemWrite` | `ItemRead` |
| GET | `/api/v1/admin/pages/faqs/listing` | admin (editor, superadmin) | — | `ListingAdmin` |
| PATCH | `/api/v1/admin/pages/faqs/listing` | admin (editor, superadmin) | `ListingWrite` | `ListingAdmin` |

## `admin/pages/privacy`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pages/privacy/collection` | admin (editor, superadmin) | — | `CollectionAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/collection` | admin (editor, superadmin) | `CollectionWrite` | `CollectionAdmin` |
| GET | `/api/v1/admin/pages/privacy/contents` | admin (editor, superadmin) | — | `ContentsAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/contents` | admin (editor, superadmin) | `ContentsWrite` | `ContentsAdmin` |
| GET | `/api/v1/admin/pages/privacy/hero` | admin (editor, superadmin) | — | `HeroAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/hero` | admin (editor, superadmin) | `HeroWrite` | `HeroAdmin` |
| GET | `/api/v1/admin/pages/privacy/introduction` | admin (editor, superadmin) | — | `IntroductionAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/introduction` | admin (editor, superadmin) | `IntroductionWrite` | `IntroductionAdmin` |
| GET | `/api/v1/admin/pages/privacy/rights` | admin (editor, superadmin) | — | `RightsAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/rights` | admin (editor, superadmin) | `RightsWrite` | `RightsAdmin` |
| GET | `/api/v1/admin/pages/privacy/sharing` | admin (editor, superadmin) | — | `SharingAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/sharing` | admin (editor, superadmin) | `SharingWrite` | `SharingAdmin` |
| GET | `/api/v1/admin/pages/privacy/support` | admin (editor, superadmin) | — | `SupportAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/support` | admin (editor, superadmin) | `SupportWrite` | `SupportAdmin` |
| GET | `/api/v1/admin/pages/privacy/usage` | admin (editor, superadmin) | — | `UsageAdmin` |
| PATCH | `/api/v1/admin/pages/privacy/usage` | admin (editor, superadmin) | `UsageWrite` | `UsageAdmin` |

## `admin/pages/shipping`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pages/shipping/contents` | admin (editor, superadmin) | — | `ContentsAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/contents` | admin (editor, superadmin) | `ContentsWrite` | `ContentsAdmin` |
| GET | `/api/v1/admin/pages/shipping/faq` | admin (editor, superadmin) | — | `FaqAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/faq` | admin (editor, superadmin) | `FaqWrite` | `FaqAdmin` |
| GET | `/api/v1/admin/pages/shipping/hero` | admin (editor, superadmin) | — | `HeroAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/hero` | admin (editor, superadmin) | `HeroWrite` | `HeroAdmin` |
| GET | `/api/v1/admin/pages/shipping/payment` | admin (editor, superadmin) | — | `PaymentAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/payment` | admin (editor, superadmin) | `PaymentWrite` | `PaymentAdmin` |
| GET | `/api/v1/admin/pages/shipping/refund` | admin (editor, superadmin) | — | `RefundAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/refund` | admin (editor, superadmin) | `RefundWrite` | `RefundAdmin` |
| GET | `/api/v1/admin/pages/shipping/returns` | admin (editor, superadmin) | — | `ReturnsAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/returns` | admin (editor, superadmin) | `ReturnsWrite` | `ReturnsAdmin` |
| GET | `/api/v1/admin/pages/shipping/shipping` | admin (editor, superadmin) | — | `BlockAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/shipping` | admin (editor, superadmin) | `BlockWrite` | `BlockAdmin` |
| GET | `/api/v1/admin/pages/shipping/support` | admin (editor, superadmin) | — | `SupportAdmin` |
| PATCH | `/api/v1/admin/pages/shipping/support` | admin (editor, superadmin) | `SupportWrite` | `SupportAdmin` |

## `admin/pages/sustainability`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/pages/sustainability/commitment` | admin (editor, superadmin) | — | `CommitmentAdmin` |
| PATCH | `/api/v1/admin/pages/sustainability/commitment` | admin (editor, superadmin) | `CommitmentCopyUpdate` | `CommitmentAdmin` |
| POST | `/api/v1/admin/pages/sustainability/commitment/items` | admin (editor, superadmin) | `CommitmentItemWrite` | `CommitmentItemRead` |
| PUT | `/api/v1/admin/pages/sustainability/commitment/items/order` | admin (editor, superadmin) | `CommitmentReorder` | `CommitmentAdmin` |
| DELETE | `/api/v1/admin/pages/sustainability/commitment/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/sustainability/commitment/items/{item_id}` | admin (editor, superadmin) | `CommitmentItemWrite` | `CommitmentItemRead` |
| GET | `/api/v1/admin/pages/sustainability/cta` | admin (editor, superadmin) | — | `CtaRead` |
| PATCH | `/api/v1/admin/pages/sustainability/cta` | admin (editor, superadmin) | `CtaWrite` | `CtaRead` |
| GET | `/api/v1/admin/pages/sustainability/durability` | admin (editor, superadmin) | — | `DurabilityAdmin` |
| PUT | `/api/v1/admin/pages/sustainability/durability` | admin (editor, superadmin) | multipart form | `DurabilityAdmin` |
| GET | `/api/v1/admin/pages/sustainability/hero` | admin (editor, superadmin) | — | `SustainabilityHeroAdmin` |
| PUT | `/api/v1/admin/pages/sustainability/hero` | admin (editor, superadmin) | multipart form | `SustainabilityHeroAdmin` |
| GET | `/api/v1/admin/pages/sustainability/impact` | admin (editor, superadmin) | — | `ImpactAdmin` |
| PATCH | `/api/v1/admin/pages/sustainability/impact` | admin (editor, superadmin) | `ImpactCopyUpdate` | `ImpactAdmin` |
| POST | `/api/v1/admin/pages/sustainability/impact/items` | admin (editor, superadmin) | `ImpactItemWrite` | `ImpactItemRead` |
| PUT | `/api/v1/admin/pages/sustainability/impact/items/order` | admin (editor, superadmin) | `ImpactReorder` | `ImpactAdmin` |
| DELETE | `/api/v1/admin/pages/sustainability/impact/items/{item_id}` | admin (editor, superadmin) | — | `Message` |
| PATCH | `/api/v1/admin/pages/sustainability/impact/items/{item_id}` | admin (editor, superadmin) | `ImpactItemWrite` | `ImpactItemRead` |
| GET | `/api/v1/admin/pages/sustainability/origin` | admin (editor, superadmin) | — | `OriginAdmin` |
| PUT | `/api/v1/admin/pages/sustainability/origin` | admin (editor, superadmin) | multipart form | `OriginAdmin` |
| GET | `/api/v1/admin/pages/sustainability/quality` | admin (editor, superadmin) | — | `QualityAdmin` |
| PUT | `/api/v1/admin/pages/sustainability/quality` | admin (editor, superadmin) | multipart form | `QualityAdmin` |

## `admin/products`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/products` | admin (editor, superadmin) | — | `AdminProductList` |
| POST | `/api/v1/admin/products` | admin (editor, superadmin) | multipart form | `AdminProductRead` |
| DELETE | `/api/v1/admin/products/bulk` | admin (editor, superadmin) | `ProductBulkDelete` | `ProductBulkDeleteResult` |
| DELETE | `/api/v1/admin/products/{product_id}` | admin (editor, superadmin) | — | 204 No Content |
| GET | `/api/v1/admin/products/{product_id}/analytics` | admin (editor, superadmin) | — | `ProductAnalyticsReport` |
| GET | `/api/v1/admin/products/{product_id}` | admin (editor, superadmin) | — | `AdminProductRead` |
| PATCH | `/api/v1/admin/products/{product_id}` | admin (editor, superadmin) | multipart form | `AdminProductRead` |

## `admin/site/contact`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/site/contact` | admin (editor, superadmin) | — | `SiteContactAdmin` |
| PUT | `/api/v1/admin/site/contact` | admin (editor, superadmin) | `SiteContactWrite` | `SiteContactAdmin` |

## `admin/site/payment`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/site/payment` | admin (editor, superadmin) | — | `PaymentSettingsAdmin` |
| POST | `/api/v1/admin/site/payment/qr` | admin (editor, superadmin) | multipart `image` (JPEG/PNG/WEBP/GIF, 5 MB) | `PaymentSettingsAdmin` |
| DELETE | `/api/v1/admin/site/payment/qr` | admin (editor, superadmin) | — | `PaymentSettingsAdmin` |

## `admin/site/footer`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| DELETE | `/api/v1/admin/site/footer` | admin (editor, superadmin) | — | `FooterAdmin` |
| GET | `/api/v1/admin/site/footer` | admin (editor, superadmin) | — | `FooterAdmin` |
| PUT | `/api/v1/admin/site/footer` | admin (editor, superadmin) | `FooterWrite` | `FooterAdmin` |
| POST | `/api/v1/admin/site/footer/logo` | admin (editor, superadmin) | multipart form | `ImageUploaded` |

## `admin/site/header`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| DELETE | `/api/v1/admin/site/header` | admin (editor, superadmin) | — | `HeaderAdmin` |
| GET | `/api/v1/admin/site/header` | admin (editor, superadmin) | — | `HeaderAdmin` |
| PUT | `/api/v1/admin/site/header` | admin (editor, superadmin) | `HeaderWrite` | `HeaderAdmin` |

## `admin/site/settings`

Home/default storefront SEO. There is no separate settings resource; this is the one row.

`SiteSettings`: `seo_title` (string ≤ 70, or `null`), `seo_description` (string ≤ 170, or `null`), `seo_title_template` (string ≤ 80, or `null`), `seo_h1_bn` (string ≤ 160, or `null`), `seo_h1_en` (string ≤ 160, or `null`). `null` means the storefront keeps its built-in copy for that field. Homepage `<title>` uses `seo_title`. Homepage H1 uses `seo_h1_bn` / `seo_h1_en` when set. A template that is set contains `%s` exactly once, for example `%s | Implesia Mart`, and no other `%`. The storefront replaces `%s` with the page title.

PATCH omits a field to keep it. `null` or `""` clears it (stored and returned as `null`). Whitespace is collapsed. An unknown field is 422. Editor or above. A viewer is 403. Anonymous is 401. Admin responses are `Cache-Control: no-store`. A successful PATCH is an `ADMIN_WRITE` audit row.

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/site/settings` | admin (editor, superadmin) | — | `SiteSettings` |
| PATCH | `/api/v1/admin/site/settings` | admin (editor, superadmin) | `SiteSettingsUpdate` (partial) | `SiteSettings` |

## `auth`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/auth/change-password` | any signed-in staff | `PasswordChangeRequest` | `Message` |
| POST | `/api/v1/auth/login` | public | `LoginRequest` | `TokenPair` |
| POST | `/api/v1/auth/logout` | public | `RefreshRequest` | `Message` |
| GET | `/api/v1/auth/me` | any signed-in staff | — | `UserRead` |
| GET | `/api/v1/auth/preferences` | any signed-in user | — | `LanguagePreferencesRead` |
| PATCH | `/api/v1/auth/preferences` | any signed-in user | `LanguagePreferencesUpdate` | `LanguagePreferencesRead` |
| POST | `/api/v1/auth/refresh` | public | `RefreshRequest` | `TokenPair` |

`LanguagePreferencesRead`: `preferred_language` and `admin_preferred_language`, each `bn`, `en`, or `null`. `null` means the client uses the surface default (Bangla for the customer and dropshipper portals, English for the admin dashboard). `UserRead` includes the same two fields.

`LanguagePreferencesUpdate` accepts either field, or both. Unknown fields and an empty object are `422`. Sending `null` clears that column. A caller can update only their own row.

Staff login with a wrong password, a missing account, or a disabled account returns `401` and `error.code` `invalid_credentials` (the message stays `Invalid email or password.`). A non-staff account that signs in through `/api/v1/auth/login` returns `403` and `error.code` `admin_access_required`. A wrong current password on `POST /api/v1/auth/change-password` returns `error.code` `current_password_incorrect`.

## `cart`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| DELETE | `/api/v1/cart` | public | — | `CartRead` |
| GET | `/api/v1/cart` | public | — | `CartRead` |
| POST | `/api/v1/cart/items` | public | `CartItemCreate` | `CartRead` |
| DELETE | `/api/v1/cart/items/{item_id}` | public | — | `CartRead` |
| PATCH | `/api/v1/cart/items/{item_id}` | public | `CartItemUpdate` | `CartRead` |

## `categories`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/categories/tree` | public | — | `CategoryTree` |
| GET | `/api/v1/categories/{slug}` | public | — | `CategoryDetail` |
| GET | `/api/v1/categories/{slug}/products` | public | — | `PublicProductList` |

`CategoryTree` nodes include `updated_at` (ISO datetime) for sitemap `lastmod`.

## `customer`

Customer account auth, profile, orders, tracking, purchased history, and in-app notifications. All routes return `Cache-Control: no-store`.

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/customer/auth/register` | public | `CustomerRegisterRequest` | `TokenPair` (201) |
| POST | `/api/v1/customer/auth/login` | public | `CustomerLoginRequest` | `TokenPair` |
| POST | `/api/v1/customer/auth/refresh` | public | `RefreshRequest` | `TokenPair` |
| POST | `/api/v1/customer/auth/logout` | public | `RefreshRequest` | `Message` |
| GET | `/api/v1/customer/preferences` | signed-in user | — | `LanguagePreferencesRead` |
| PATCH | `/api/v1/customer/preferences` | signed-in user | `LanguagePreferencesUpdate` | `LanguagePreferencesRead` |
| GET | `/api/v1/customer/profile` | signed-in customer | — | `CustomerProfileRead` |
| PATCH | `/api/v1/customer/profile` | signed-in customer | `CustomerProfileUpdate` | `CustomerProfileRead` |
| POST | `/api/v1/customer/profile/avatar` | signed-in customer | multipart `file` | `CustomerProfileRead` |
| DELETE | `/api/v1/customer/profile/avatar` | signed-in customer | — | `CustomerProfileRead` |
| POST | `/api/v1/customer/change-password` | signed-in customer | `CustomerPasswordChangeRequest` | `Message` |
| POST | `/api/v1/customer/cart/merge` | signed-in customer | `CartMergeRequest` | `CartRead` |
| GET | `/api/v1/customer/orders` | signed-in customer | — | `Page[CustomerOrderSummary]` |
| GET | `/api/v1/customer/orders/{order_number}` | signed-in customer | — | `CustomerOrderDetail` |
| GET | `/api/v1/customer/orders/{order_number}/tracking` | signed-in customer | — | `OrderTrackingDetail` |
| GET | `/api/v1/customer/dashboard-summary` | signed-in customer | — | `CustomerDashboardStats` |
| GET | `/api/v1/customer/purchased-products` | signed-in customer | — | `list[PurchasedProductItem]` |
| GET | `/api/v1/customer/notifications` | signed-in customer | — | `NotificationListResponse` |
| GET | `/api/v1/customer/notifications/{notification_id}` | signed-in customer | — | `NotificationDetailRead` |
| PATCH | `/api/v1/customer/notifications/{notification_id}` | signed-in customer | `{ "is_read": true }` | `NotificationRead` |
| PATCH | `/api/v1/customer/notifications/{notification_id}/read` | signed-in customer | — | `Message` |
| POST | `/api/v1/customer/notifications/mark-all-read` | signed-in customer | — | `Message` |
| DELETE | `/api/v1/customer/notifications/{notification_id}` | signed-in customer | — | `Message` |

- `GET`/`PATCH /customer/preferences`: same body as `/auth/preferences`. The portal switch writes `preferred_language`. `CustomerProfileRead.preferred_language` repeats that column.
- Customer register/login errors keep their English `message` and add a stable `error.code`: `phone_already_registered`, `email_already_registered`, `invalid_credentials`, `current_password_incorrect`. The UI translates the code.
- `PATCH /customer/profile`: omits fields to leave them unchanged; explicitly sending `null` or `""` (or whitespace) for optional `email`, `district`, `area`, or `address` clears the stored value to `null`.
- `DELETE /customer/profile/avatar`: sets `avatar_url` to `null`, removes the owned file under `/media/avatars/`, and returns `CustomerProfileRead`.
- `GET /customer/profile` and `GET /customer/dashboard-summary`: `email_verified_at` is `users.email_verified_at` (`null` when the address is unverified). `POST /customer/email/send-verification` returns `already_verified=true` only when that column is set.
- `GET /customer/dashboard-summary`: returns `total_orders`, `active_orders`, `delivered_orders`, `cancelled_orders`, `total_products_purchased` (sum of `OrderItem.quantity` across non-cancelled/non-returned orders), `unread_notifications` (within the last 30 days), `total_spent`, `customer_name`, `phone`, `email`, `email_verified_at`.
- `GET /customer/orders/{order_number}/tracking`: returns `order_number`, `status`, `courier_name`, `tracking_number`, `tracking_url` (`null` until live courier API integration), `live_events` (`[]` until live courier API integration), and `timeline` (`status`, `label`, `description`, `timestamp`, `completed`). Timestamps come from `order_activities` (`status_changed`), `order.created_at`, `order.delivered_at`, and `order.returned_at` (never fabricated from `order.updated_at`). `cancelled` and `returned` orders return reached forward steps followed by a completed terminal `cancelled` or `returned` step.
- `GET /customer/purchased-products`: returns full purchase line history across `confirmed`, `packed`, `shipped`, and `delivered` orders (newest order first; repeat purchases of the same product across orders are preserved). Each item includes `product_id`, `title`, `slug`, `image_url`, `price`, `quantity`, `line_total`, `purchased_at`, `order_number`, `order_status`, `payment_method`, `paid_amount`, `due_amount`, `payment_status` (`paid`, `partial`, `cod_due`, or `unpaid`), and `can_review` (accurate per `product_id`).
- `GET /customer/notifications`: returns notifications within the last 30 days plus `unread_count`, and automatically purges rows older than 30 days from `customer_notifications`. Each item includes nullable `action_url` (site path, max 500). `GET`/`PATCH /customer/notifications/{notification_id}` return the same field. `DELETE /customer/notifications/{notification_id}` deletes an individual notification owned by the caller (404 otherwise). Notifications are automatically created on new online orders (for logged-in or phone-matched customers), admin single-order status updates, and admin bulk-status updates. A rejected dropshipper application stores `action_url="/dropshipper/apply"` and keeps the rejection reason in `message`. `notification.created` WebSocket envelopes and customer Web Push payloads include `action_url`.

## `reviews`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/products/{product_id}/reviews` | public | — | `ProductReviewPage` |
| GET | `/api/v1/products/{product_id}/can-review` | signed-in customer | — | `CanReviewResponse` |
| POST | `/api/v1/products/{product_id}/reviews` | signed-in customer | `ProductReviewCreate` | `ProductReviewRead` (201) |

## `delivery`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/delivery` | public | — | `DeliveryRatesRead` |
| GET | `/api/v1/delivery/locations` | public (`Cache-Control: public, max-age=300`) | — | `DeliveryLocationsResponse` (`provider`, `districts: [{name, areas}]`, `total_areas`) |

## `home/banner`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/banner` | public | — | `HomeBannerPublic` |

## `home/categories`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/categories` | public | — | `CategoryPublic` |

## `home/faq`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/faq` | public | — | `FaqPublic` |

## `home/featured`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/featured` | public | — | `FeaturedPublic` |

## `home/newsletter`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/newsletter` | public | — | `NewsletterPublic` |

## `home/media`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/media` | public | — | `MediaPublic or null` |

## `home/promo`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/promo` | public | — | `PromoPublic or null` |

## `home/reviews`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/reviews` | public | — | `ReviewPublic` |

## `home/showcase`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/showcase` | public | — | `ShowcasePublic` |

## `home/trust`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/home/trust` | public | — | `TrustPublic` |

## `inquiries`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/inquiries` | public | `InquiryCreate` | `InquiryReceipt` |

## `orders`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/orders` | public | `OrderCreate` | `OrderRead` |
| POST | `/api/v1/orders/lookup` | public | `OrderLookup` | `PublicOrderRead` |
| POST | `/api/v1/orders/quote` | public | `OrderQuoteRequest` | `QuoteRead` |

`OrderCreate` takes `payment_method` (`cod` default, or `bangla_qr`), `advance_percent` (25/50/75/100, only for `bangla_qr`) and `payment_reference` (transaction ID or sender number, required for `bangla_qr`; spaces removed, then 4–64 letters, digits, `+` or `-`). The amounts are never accepted from the client. `QuoteRead.bangla_qr_options` lists `{percent, advance, due}` for the total after any coupon (empty when no QR is set). `OrderRead` and `PublicOrderRead` return `payment_method`, `advance_percent`, `advance_amount`, `due_amount`, `coupon_code`, and `coupon_discount`; `OrderRead` (placed order, admin) also returns `payment_reference`, `delivered_at`, and `returned_at`. `coupon_code` and `coupon_discount` are null when the order did not use a coupon. A free-delivery coupon that takes no merchandise off stores `coupon_discount` 0.

`OrderQuoteRequest` adds optional `coupon_code` (string, blank means none) and optional `phone` (same mobile form as an order; blank means none). `phone` is only so the quote can check the per-phone limit and the first-order rule. Order create always has a phone, so those two are always checked there. `QuoteRead.coupon` is null when no code was sent. Otherwise:

```json
{
  "code": "EID10",
  "valid": true,
  "discount": 100,
  "free_delivery": false,
  "error_code": null,
  "message": null
}
```

An invalid code keeps the quote at 200. `valid` is false, `discount` is 0, and `error_code` / `message` are set. `subtotal` stays the merchandise after the quantity discount. A valid coupon reduces `total` and, when `free_delivery` is true, sets `shipping` to 0. `total = subtotal − discount + shipping`.

`OrderCreate.coupon_code` is optional. The server prices the discount again inside the order transaction. A code that is not valid at that moment is 422 and the order is not saved. The body is the usual envelope, not a new top-level `error_code`:

```json
{
  "error": {
    "code": "coupon_expired",
    "message": "এই কুপনের মেয়াদ শেষ হয়ে গেছে।",
    "details": null
  }
}
```

Codes: `coupon_not_found`, `coupon_inactive`, `coupon_not_started`, `coupon_expired`, `coupon_min_amount` (the message includes the minimum in ৳ with Bengali digits), `coupon_usage_limit`, `coupon_phone_limit`, `coupon_first_order_only`, `coupon_not_eligible`. The Bangla sentences are in BUSINESS_LOGIC.md. Sending `coupon_discount`, `total`, `shipping`, or `unit_price` is 422 because those fields are not accepted. They are never applied.

`OrderCreate.tracking` is optional: `{ "fbp": string|null, "fbc": string|null, "event_source_url": string|null }`. Each field is optional. A value that is not a string, is blank, or is longer than 500 characters is dropped. Unknown keys inside `tracking` are dropped. A missing `tracking`, or a `tracking` that is not an object, is ignored and the order is still placed. Other unknown fields on the order body are still `422`.

`OrderCreate.turnstile_token` is optional (string, max 2048, blank becomes omitted). It is the only Turnstile input. `X-Turnstile-Token` is ignored. When `TURNSTILE_SECRET_KEY` is set, a new `POST /orders` calls Cloudflare siteverify before the order is saved. `remoteip` is `CF-Connecting-IP` when that header is an IP. Failure is 400:

```json
{
  "error": {
    "code": "turnstile_failed",
    "message": "নিরাপত্তা যাচাই ব্যর্থ হয়েছে, আবার চেষ্টা করুন",
    "details": null
  }
}
```

The same body is returned when `ENVIRONMENT` is `production` and `TURNSTILE_SECRET_KEY` is empty. Set that variable before a production deploy or public checkout stays refused. Outside production an empty secret skips the check. A replay of an `Idempotency-Key` that already created an order does not need a token. `POST /orders/quote`, `POST /orders/lookup`, and admin order routes, including `POST /admin/orders/offline`, do not accept or require the token.

`POST /orders` returns `order_number` (same string as `number`) and `analytics_event_id` (`purchase_<order_number>`). When `META_PIXEL_ID` and `META_CAPI_TOKEN` are both set, a successful create also sends one Meta Conversions API `Purchase` with that event id after the order is committed. `custom_data.value` is the post-coupon total. When `coupon_code` is set, `custom_data.coupon` is that code. `user_data` includes hashed phone, email, name, district, country `bd`, and `external_id`, plus the client IP, user agent, and `fbp` / `fbc` when they were sent. `META_TEST_EVENT_CODE`, when set, is sent as `test_event_code`. The response does not wait on Meta and does not change if Meta fails. A replay of the same `Idempotency-Key` returns the same ids and does not send again. Offline and other admin-created orders do not send the Purchase. When `EMAIL_ORDER_CONFIRMATION_ENABLED` is true and the order has a valid email, a newly committed public order also queues a bilingual `order_confirmation` email after commit. Email scheduling or sending failure does not change the `201` response. Later status updates do not send customer confirmation or status emails. `POST /orders/quote` and `POST /orders/lookup` do not accept the Meta `tracking` object and do not return `analytics_event_id`. Lookup does return `coupon_code` and `coupon_discount`.

### Public order lookup

`POST /api/v1/orders/lookup` is public and `no-store`. It is the only order-status lookup. Rate limit: `RATE_LIMIT_ORDER_LOOKUP` (default `30/minute`) per client address. Over the limit is `429` with `error.code` `rate_limited`.

`OrderLookup` (`extra` forbidden). `phone` is required (the same Bangladesh mobile forms as checkout, compared as `01XXXXXXXXX`). Send exactly one of `number` or `tracking_number`. Both, or neither, is `422` with message `Send the order number or the tracking number, and the phone`.

- `number`: `IM-` plus 8 hex characters. Spaces are removed and letters are upper-cased. A wrong shape is `422`.
- `tracking_number`: the courier consignment id, trimmed, 1–120 characters. Match is exact and case-insensitive. It is not a search prefix.

A wrong phone, an unknown number, and an unknown tracking id all return the same `404` body, `Order not found`. The response does not say which part failed. When several orders share one tracking id and the same phone, the newest `created_at` (then `id`) is returned. A tracking id that belongs to a different phone is `404`.

```json
{ "number": "IM-AB12CD34", "phone": "01700000000" }
```

```json
{ "tracking_number": "Pathao-9", "phone": "01700000000" }
```

`PublicOrderRead` adds `timeline` and `items[].variant_label`. It still has no order id, email, street address, area, district, notes, staff fields, costs, or the SMS claim timestamps.

`due_amount` is the cash still to collect. For COD that is the delivery amount. For Bangla QR it is the remainder after the advance. An older order whose `due_amount` column is NULL is returned as the total minus the advance.

`items` is the summary: `title`, `variant_label` (option labels joined with `" / "`, `""` when there are none), `quantity`, `unit_price`, `line_total`, plus `slug`, `product_id` (null after the product is deleted), `image_src`, and `selection` so the page can link to `/products/{id}`.

`timeline` is only `{ "status", "at" }`. `status` is the stored value (`new`, `confirmed`, `packed`, `shipped`, `delivered`, `cancelled`, `returned`). The first event is `new` at `created_at`. Later events are the `status_changed` activity times. `delivered_at` and `returned_at` are added when those columns are set and no activity row recorded that status. There is no actor and no note. An order from before the activity log may only have the placed event, plus delivery or return when those columns were filled. The current `status` field is still the order's status even when the timeline has no time for it.

```json
{
  "number": "IM-AB12CD34",
  "status": "shipped",
  "customer_name": "Rina Akter",
  "phone": "017••••000",
  "delivery_zone": "outside",
  "subtotal": 900,
  "shipping": 130,
  "total": 1030,
  "coupon_code": null,
  "coupon_discount": null,
  "courier_name": "Pathao",
  "tracking_number": "Pathao-9",
  "payment_method": "cod",
  "advance_percent": null,
  "advance_amount": 0,
  "due_amount": 1030,
  "items": [
    {
      "title": "Track gown",
      "slug": "track-gown",
      "product_id": "…",
      "image_src": "/media/products/gown.jpg",
      "unit_price": 900,
      "quantity": 1,
      "line_total": 900,
      "variant_label": "M",
      "selection": [{ "name": "Size", "label": "M", "swatch": "" }]
    }
  ],
  "timeline": [
    { "status": "new", "at": "2026-11-16T09:00:00Z" },
    { "status": "confirmed", "at": "2026-11-16T10:00:00Z" },
    { "status": "shipped", "at": "2026-11-16T12:00:00Z" }
  ],
  "created_at": "2026-11-16T09:00:00Z"
}
```

The storefront order-status page should read `number` from the query (`/order-status?number=IM-AB12CD34`) and still require the phone before calling this route. The link in the customer message uses that query. The phone is not put in the URL.

### Customer status messages

There is no new route. When a single `PATCH` or `POST /bulk-status` actually moves an order to `confirmed` or `shipped`, the API may queue a short Bengali SMS for that order's phone. Online and offline orders are both included. Packed, delivered, cancelled, and returned do not send. An order that is already in the target status does not send again.

The queue runs after the status commit. A send error, a timeout, or an exception does not change the HTTP status of the update. The `PATCH` body is built before the send finishes, so `activity` on that response may not include the message row yet. The next read of the order does.

The activity action is `customer_message`. `detail` is `{ "status": "confirmed"|"shipped", "result": "logged"|"skipped"|"failed", "provider": "log"|"noop" }`. It has no phone, no message body, and no token. `actor_user_id` is null.

Sending is off unless `CUSTOMER_SMS_ENABLED` is true. `CUSTOMER_SMS_ON_CONFIRMED` and `CUSTOMER_SMS_ON_SHIPPED` default true and apply only when the master flag is on. `CUSTOMER_SMS_PROVIDER` is `log` (write the text to the API log, result `logged`) or `noop` (drop it, result `skipped`). An empty phone is skipped and not claimed. The claim is one conditional update of `customer_sms_confirmed_at` or `customer_sms_shipped_at`. Those columns are not in any response. A failed send still keeps the claim, so the same status is not sent again.

Confirmed text: `Implesia: অর্ডার {number} নিশ্চিত। মোট ৳{total}, বাকি ৳{due}। স্ট্যাটাস: {url}`. Shipped text: `Implesia: অর্ডার {number} পাঠানো হয়েছে। কুরিয়ার {courier}, ট্র্যাকিং {tracking}। স্ট্যাটাস: {url}`. A missing courier or tracking is left out of that sentence. `{url}` is `{ADMIN_BASE_URL}/order-status?number={number}` and the whole status sentence is left out when `ADMIN_BASE_URL` is empty. The phone number is not in the text. `বাকি` is `due_amount`, or the total minus the advance when that column is NULL.

No SMS or WhatsApp gateway is called. The SSL Wireless keys in `.env.example` are not read. Setting them does not send a message.

## `pages/about`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/pages/about/cta` | public | — | `CtaPublic` |
| GET | `/api/v1/pages/about/dresses` | public | — | `DressesPublic` |
| GET | `/api/v1/pages/about/hero` | public | — | `AboutHeroPublic` |
| GET | `/api/v1/pages/about/mission` | public | — | `MissionPublic` |
| GET | `/api/v1/pages/about/stats` | public | — | `StatsPublic` |
| GET | `/api/v1/pages/about/steps` | public | — | `StepsPublic` |
| GET | `/api/v1/pages/about/stories` | public | — | `StoriesPublic` |
| GET | `/api/v1/pages/about/values` | public | — | `ValuesPublic` |

## `pages/blogs`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/pages/blogs/categories` | public | — | `CategoriesPublic` |
| GET | `/api/v1/pages/blogs/cta` | public | — | `CtaPublic` |
| GET | `/api/v1/pages/blogs/hero` | public | — | `HeroPublic` |
| GET | `/api/v1/pages/blogs/listing` | public | — | `ListingPublic` |
| GET | `/api/v1/pages/blogs/posts` | public | — | `PostsPublic` |
| GET | `/api/v1/pages/blogs/posts/{slug}` | public | — | `PostPublic` |
| GET | `/api/v1/pages/blogs/related` | public | — | `RelatedPublic` |

## `pages/contact`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/pages/contact/details` | public | — | `DetailsPublic` |
| GET | `/api/v1/pages/contact/faq` | public | — | `FaqPublic` |
| GET | `/api/v1/pages/contact/form` | public | — | `FormPublic` |
| GET | `/api/v1/pages/contact/hero` | public | — | `HeroPublic` |
| GET | `/api/v1/pages/contact/support` | public | — | `SupportPublic` |

## `pages/faqs`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/pages/faqs/callout` | public | — | `CalloutPublic` |
| GET | `/api/v1/pages/faqs/categories` | public | — | `CategoriesPublic` |
| GET | `/api/v1/pages/faqs/help` | public | — | `HelpPublic` |
| GET | `/api/v1/pages/faqs/hero` | public | — | `HeroPublic` |
| GET | `/api/v1/pages/faqs/items` | public | — | `ItemsPublic` |
| GET | `/api/v1/pages/faqs/listing` | public | — | `ListingPublic` |

## `pages/privacy`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/pages/privacy/collection` | public | — | `CollectionPublic` |
| GET | `/api/v1/pages/privacy/contents` | public | — | `ContentsPublic` |
| GET | `/api/v1/pages/privacy/hero` | public | — | `HeroPublic` |
| GET | `/api/v1/pages/privacy/introduction` | public | — | `IntroductionPublic` |
| GET | `/api/v1/pages/privacy/rights` | public | — | `RightsPublic` |
| GET | `/api/v1/pages/privacy/sharing` | public | — | `SharingPublic` |
| GET | `/api/v1/pages/privacy/support` | public | — | `SupportPublic` |
| GET | `/api/v1/pages/privacy/usage` | public | — | `UsagePublic` |

## `pages/shipping`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/pages/shipping/contents` | public | — | `ContentsPublic` |
| GET | `/api/v1/pages/shipping/faq` | public | — | `FaqPublic` |
| GET | `/api/v1/pages/shipping/hero` | public | — | `HeroPublic` |
| GET | `/api/v1/pages/shipping/payment` | public | — | `PaymentPublic` |
| GET | `/api/v1/pages/shipping/refund` | public | — | `RefundPublic` |
| GET | `/api/v1/pages/shipping/returns` | public | — | `ReturnsPublic` |
| GET | `/api/v1/pages/shipping/shipping` | public | — | `BlockPublic` |
| GET | `/api/v1/pages/shipping/support` | public | — | `SupportPublic` |

## `pages/sustainability`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/pages/sustainability/commitment` | public | — | `CommitmentPublic` |
| GET | `/api/v1/pages/sustainability/cta` | public | — | `CtaRead` |
| GET | `/api/v1/pages/sustainability/durability` | public | — | `DurabilityPublic` |
| GET | `/api/v1/pages/sustainability/hero` | public | — | `SustainabilityHeroPublic` |
| GET | `/api/v1/pages/sustainability/impact` | public | — | `ImpactPublic` |
| GET | `/api/v1/pages/sustainability/origin` | public | — | `OriginPublic` |
| GET | `/api/v1/pages/sustainability/quality` | public | — | `QualityPublic` |

## `products`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/products` | public | — | `PublicProductList` |
| GET | `/api/v1/products/by-slug/{slug}` | public | — | `PublicProductDetail` |
| GET | `/api/v1/products/{product_id}` | public | — | `PublicProductDetail` |

## `search`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/search` | public | — | `SearchResults` |

## `site/contact`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/site/contact` | public | — | `SiteContactPublic` |

## `site/payment`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/site/payment` | public (anonymous 200 uses the public catalog cache header) | — | `PaymentSettingsPublic` (`bangla_qr_src` or `null`, `bangla_qr_enabled`) |

## `site/footer`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/site/footer` | public | — | `FooterPublic` |

## `site/header`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/site/header` | public | — | `HeaderPublic` |

## `site/settings`

Same `SiteSettings` object as `GET /api/v1/admin/site/settings`. `null` means the storefront keeps its built-in title, description, or title template. Anonymous `GET` uses the public catalog cache header. The API does not cache the row itself.

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/site/settings` | public (anonymous 200 uses the public catalog cache header) | — | `SiteSettings` (`seo_title`, `seo_description`, `seo_title_template`, `seo_h1_bn`, `seo_h1_en`; each string or `null`) |

## `users`

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/users` | admin (superadmin only) | — | `Page[UserRead]` |
| POST | `/api/v1/users` | admin (superadmin only) | `UserCreate` | `UserRead` |
| DELETE | `/api/v1/users/{user_id}` | admin (superadmin only) | — | 204 No Content |
| GET | `/api/v1/users/{user_id}` | admin (superadmin only) | — | `UserRead` |
| PATCH | `/api/v1/users/{user_id}` | admin (superadmin only) | `UserUpdate` | `UserRead` |

## `customer/conversations` (Direct Communication — Phase 19)

All routes set `Cache-Control: no-store` and strictly isolate rows to `conversation.customer_id == current_user.id`. Internal staff notes (`is_internal_note=true`) are never returned.

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/customer/conversations` | signed-in user | `page`, `page_size` (1–50) | `CustomerConversationListResponse` (`items`, `total`, `total_unread`, `page`, `page_size`, `pages`) |
| POST | `/api/v1/customer/conversations` | signed-in user | `ConversationCreateRequest` (`order_id`, `product_id`, `subject`, `initial_message`) | `201 ConversationRead` (reuses active open/pending support thread for same context) |
| GET | `/api/v1/customer/conversations/{conversation_id}/messages` | signed-in owner | `before_created_at`, `before_id`, `limit` (1–50) | `MessageCursorPage` |
| POST | `/api/v1/customer/conversations/{conversation_id}/messages` | signed-in owner | `CustomerMessageCreateRequest` (`body`, `attachment_url`) | `201 MessageRead` |
| POST | `/api/v1/customer/conversations/{conversation_id}/attachment` | signed-in owner | multipart `file` (image) | `201 AttachmentUploadResponse` (`{"url": "/media/chat/..."}`) |
| POST | `/api/v1/customer/conversations/{conversation_id}/read` | signed-in owner | — | `MarkReadResponse` |

## `admin/communication` (Direct Communication — Phase 19)

Protected by dynamic RBAC module `communication` (`read` for GET & `/read`; `write` for POST message/attachment and PATCH conversation). All writes are audit-logged and `Cache-Control: no-store`.

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/communication/summary` | staff (`communication:read`) | — | `AdminCommunicationSummaryResponse` (open/pending/resolved/closed/unassigned/unread counts overall & by channel `type`) |
| GET | `/api/v1/admin/communication/conversations` | staff (`communication:read`) | `type`, `status`, `assigned` (`unassigned`/`me`/`assigned`/UUID), `assigned_staff_id`, `q`, `page`, `page_size` | `Page[ConversationRead]` |
| GET | `/api/v1/admin/communication/conversations/{conversation_id}` | staff (`communication:read`) | — | `AdminConversationDetailRead` (includes customer profile, linked order/product, 5 recent orders, `customer_is_online`) |
| GET | `/api/v1/admin/communication/conversations/{conversation_id}/messages` | staff (`communication:read`) | `before_created_at`, `before_id`, `limit` (1–50) | `MessageCursorPage` (includes internal notes) |
| POST | `/api/v1/admin/communication/conversations/{conversation_id}/messages` | staff (`communication:write`) | `AdminMessageCreateRequest` (`body`, `attachment_url`, `is_internal_note`) | `201 MessageRead` |
| POST | `/api/v1/admin/communication/conversations/{conversation_id}/attachment` | staff (`communication:write`) | multipart `file` (image) | `201 AttachmentUploadResponse` |
| PATCH | `/api/v1/admin/communication/conversations/{conversation_id}` | staff (`communication:write`) | `AdminConversationUpdateRequest` (`status`, `assigned_staff_id` — explicit `null` unassigns) | `ConversationRead` |
| POST | `/api/v1/admin/communication/conversations/{conversation_id}/read` | staff (`communication:read`) | — | `MarkReadResponse` |

## `admin/courier` (Steadfast Courier Operations — Phase 23)

Protected by dynamic RBAC module `orders` (`read` for GET routes; `write` for POST routes). All routes set `Cache-Control: no-store` and writes are audit-logged. Uses a Redis-backed 3-strike 10-minute `401` circuit breaker (returns `503 steadfast_circuit_open` when tripped).

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/courier/steadfast/ping` | staff (`orders:read`) | — | `SteadfastPingResponse` (`configured`, `ok`, `balance`, `circuit_open`, `circuit_retry_after_seconds`) |
| POST | `/api/v1/admin/courier/steadfast/orders/{order_id}/book` | staff (`orders:write`) | optional `BookOrderRequest` | `CourierShipmentRead` (`409` if already booked or cancelled/returned) |
| POST | `/api/v1/admin/courier/steadfast/orders/bulk-book` | staff (`orders:write`) | `BulkBookOrdersRequest` (`order_ids`, `note`) | `BulkBookOrdersResponse` (per-item `booked`/`skipped`/`error` with HTTP 200 field error inspection) |
| POST | `/api/v1/admin/courier/steadfast/orders/{order_id}/refresh-status` | staff (`orders:write`) | — | `RefreshStatusResponse` (60s Redis cooldown; auto-syncs final delivered/returned statuses) |
| GET | `/api/v1/admin/courier/steadfast/orders/{order_id}/tracking` | staff (`orders:read`) | — | `OrderTrackingResponse` (60s Redis cache) |
| POST | `/api/v1/admin/courier/steadfast/pickup-request` | staff (`orders:write`) | optional `PickupRequestCreate` | `PickupRequestResponse` |
| POST | `/api/v1/admin/courier/steadfast/return-requests` | staff (`orders:write`) | `ReturnRequestCreate` | `ReturnRequestResponse` |
| GET | `/api/v1/admin/courier/steadfast/return-requests` | staff (`orders:read`) | — | `list[dict]` |
| GET | `/api/v1/admin/courier/steadfast/return-requests/{request_id}` | staff (`orders:read`) | — | `dict` |
| GET | `/api/v1/admin/courier/steadfast/overview` | staff (`orders:read`) | optional `start_date`, `end_date` | `SteadfastOverviewResponse` (`balance`, `parcel_states`, `stats`, `cached`) |
| POST | `/api/v1/admin/courier/steadfast/sync-locations` | staff (`orders:write`) | — | `SyncLocationsResponse` |
| GET | `/api/v1/admin/courier/steadfast/balance` | admin (superadmin only) | — | `SteadfastBalanceResponse` (`current_balance`, `raw`) |
| GET | `/api/v1/admin/courier/steadfast/payments` | admin (superadmin only) | `page`, `page_size` (1–100) | `SteadfastPaymentsListResponse` |
| GET | `/api/v1/admin/courier/steadfast/payments/{payment_id}` | admin (superadmin only) | — | `SteadfastPaymentDetailResponse` (`payment`, `matched_orders`, `unmatched_parcels`, `already_reconciled_count`, `pending_reconcile_count`) |
| POST | `/api/v1/admin/courier/steadfast/payments/{payment_id}/reconcile` | admin (superadmin only) | — | `SteadfastReconcileResponse` (atomic, idempotent COD settlement) |

## `webhooks` (Inbound Courier Webhooks — Phase 24)

| Method | Path | Access | Request body | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/webhooks/steadfast` | `STEADFAST_WEBHOOK_SECRET` (Bearer or `X-Steadfast-Webhook-Secret`; fails closed if unset) | Steadfast webhook JSON | `SteadfastWebhookResponse` (`ok`, `status: processed/duplicate/ignored`, `event_key`, `order_number`, `order_status`, `delivery_status`, `return_status`, `is_return_received`) |

## Partner Storefront Publish, Owner Preview & Admin Diagnostic (Step 1)

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/dropshipper/store` | partner (`CurrentUser`, `no-store`) | — | `DropshipperStoreRead` (includes `published_at`, `publish_readiness`; read-only for suspended partner with existing store) |
| GET | `/api/v1/dropshipper/store/readiness` | partner (`CurrentUser`, `no-store`) | — | `StorePublishReadiness` (`can_publish`, `is_published`, `published_at`, `partner_status`, `active_products_count`, `blockers`) |
| POST | `/api/v1/dropshipper/store/publish` | partner (`CurrentUser`, `no-store`) | — | `DropshipperStoreRead` (`422` with blocker `error.code` + bilingual details if not ready; writes `DROPSHIPPER_STORE_PUBLISHED` audit event) |
| POST | `/api/v1/dropshipper/store/unpublish` | partner (`CurrentUser`, `no-store`) | — | `DropshipperStoreRead` (sets `is_published=false`, `published_at=null`, writes `DROPSHIPPER_STORE_UNPUBLISHED`) |
| GET | `/api/v1/dropshipper/store/preview` | partner owner (`CurrentUser`, `no-store`) | — | `PublicStorefrontRead` (owner-only draft preview; 401 guest, 404 if user has no store) |
| GET | `/api/v1/dropshipper/store/preview/products` | partner owner (`CurrentUser`, `no-store`) | `q`, `category`, `featured`, `page`, `page_size` | `PublicStoreProductListResponse` |
| GET | `/api/v1/dropshipper/store/preview/products/{product_slug}` | partner owner (`CurrentUser`, `no-store`) | — | `PublicStoreProductRead` |
| GET | `/api/v1/public/stores/{slug}` | public (rate-limited) | — | `200 PublicStorefrontRead`, `301` (`Location` + `X-Store-Redirect-Slug`, `Cache-Control: no-store`) on historical slug, or `404`. `200` and `404` send `Cache-Control: private, no-store` plus `CDN-Cache-Control: no-store` and `Cloudflare-CDN-Cache-Control: no-store`. |
| GET | `/api/v1/public/stores/{slug}/routing` | public (rate-limited) | — | `200 PublicStoreRoutingRead` or `404`. Same `private, no-store` visibility cache headers as the store document. |
| GET | `/api/v1/public/stores/{slug}/products` | public (rate-limited) | `q`, `category`, `featured`, `page`, `page_size` | `200 PublicStoreProductListResponse`, `301` on historical slug, or `404`. Same `private, no-store` visibility cache headers. |
| GET | `/api/v1/public/stores/{slug}/products/{product_slug}` | public (rate-limited) | — | `200 PublicStoreProductRead`, `301` on historical slug, or `404`. Same `private, no-store` visibility cache headers. |
| GET | `/api/v1/admin/dropshipping/store-diagnostic` | staff (`dropshipping:read`, `no-store`) | `slug` and/or `profile_id` | `AdminStoreDiagnosticRead` (read-only visibility check) |
| GET | `/api/v1/admin/dropshipping/partners` | staff (`dropshipping:read`, `no-store`) | `status`, `tier`, `q`, `page`, `page_size` | `AdminDropshipperListResponse` (each item now includes `store_slug`, `store_published`, `store_published_at`) |

## `public/dropshipping` & `public/stores` (Phase 0A-2 updates)

| Method | Path | Access | Request body / Headers | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/public/dropshipping/settings` | public (rate-limited, 60s Redis cache) | — | `PublicDropshippingSettingsRead` (`enabled`, `registration_fee`, `payout_unlock_days`, `min_withdrawal_amount`, `require_cod_reconciled`, `rto_charge_mode`, `approval_review_time_bn/en`, `launch_mode_enabled`, `launch_mode_note_bn/en`, `calc_example_*`, `active_catalog_count`, `active_partners_count`, `payout_methods`). Does not include `rto_fixed_fee`. |
| GET | `/api/v1/public/dropshipping/catalog-preview` | public (rate-limited, 60s Redis cache) | `limit` (1–12, default 6) | `PublicCatalogPreviewResponse` — ONLY `id`, `title`, `image`, `retail_price`, `estimated_profit_min`, `estimated_profit_max` (never cost/wholesale/stock) |
| GET | `/api/v1/public/dropshipping/settings` | public (rate-limited, 60s Redis cache) | — | `PublicDropshippingSettingsRead` (`enabled`, `registration_fee`, `payout_unlock_days`, `min_withdrawal_amount`, `require_cod_reconciled`, `show_home_dual_strip`, `approval_review_time_bn/en`, `payout_methods`) |
| POST | `/api/v1/public/stores/{slug}/orders` | public (rate-limited + Turnstile fail-closed in production) | `PublicStoreOrderCreateRequest` (now accepts `turnstile_token`), `Idempotency-Key` header | `201 PublicStoreOrderCreateResponse` (`400 turnstile_failed` on missing/invalid token) |

## Soft NID OCR check (browser only)

OCR is not run on the server. `POST /api/v1/dropshipper/apply` accepts two optional fields. Older clients that omit them still receive `201`. A bad OCR result does not reject the application; the server stores `needs_review` instead of a spoofed `passed`.

`nid_check_details` object (extra keys are `422`):

| Field | Type | Limits |
| --- | --- | --- |
| `keywords_found` | string[] | max 20 items, 64 characters each |
| `keyword_match` | bool | |
| `number_match` | bool | |
| `extracted_numbers` | string[] | max 20 items, 64 characters each |
| `typed_nid_length` | int | 0–40 |
| `engine` | string | max 64 |
| `langs` | string | max 64 |
| `confidence` | float or null | 0–100 when set |
| `checked_at` | ISO-8601 datetime | |

`passed` is stored only when `keyword_match` and `number_match` are true and some `extracted_numbers` entry equals the typed NID (digits; spaces and dashes ignored). Otherwise `nid_check_status` is `needs_review`.

These two fields are **not** on `POST /apply` or `GET /api/v1/dropshipper/me`. They are on:

| Method | Path | Access | Response fields |
| --- | --- | --- | --- |
| GET | `/api/v1/admin/dropshipping/partners/{profile_id}` | staff (`dropshipping:read`) | `nid_check_status`: `passed` \| `needs_review` \| `null`; `nid_check_details`: the object above or `null` |
| GET | `/api/v1/admin/dropshipping/partners` | staff (`dropshipping:read`) | same two fields on each list item |

Invalid typed NID (`422`, `validation_error`): `error.message` is English (`NID number must be 10, 13, or 17 digits`) and `error.message_bn` is Bangla. Lengths 10, 13, and 17 are accepted. Blank is still accepted.

NID upload (`POST /api/v1/dropshipper/profile/upload`, `field` `nid_front` or `nid_back`): Content-Type must be `image/jpeg`, `image/jpg`, `image/pjpeg`, `image/png`, or `image/webp`, and the magic bytes must be that same type. Max size is 5 MB (`kyc_file_too_large`). Wrong type is `invalid_kyc_file_type`.

## `dropshipper` & `admin/dropshipping` — Private KYC / NID Storage (Phase 0B)

All private KYC endpoints return `Cache-Control: no-store`. Raw storage keys and legacy `nid_front_url`/`nid_back_url` columns are never exposed.

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/dropshipper/profile/upload` | signed-in user (rate-limited `RATE_LIMIT_KYC_UPLOADS`) | multipart `file`, form `field` (`shop_logo` \| `nid_front` \| `nid_back`) | `DropshipperUploadResponse` (`field`, `url` (`null` for NIDs), `upload_token`, `preview_url`, `expires_at`) |
| POST | `/api/v1/dropshipper/apply` | signed-in user | `DropshipperApplyRequest` (`nid_front_token`, `nid_back_token`; extra fields rejected 422) | `DropshipperProfileRead` (`has_nid_front`, `has_nid_back`, `has_legacy_unmigrated_nid`) |
| GET | `/api/v1/dropshipper/me/nid-urls` | signed-in owner | — | `DropshipperNidSignedUrlsRead` (`nid_front_url`, `nid_back_url`, `expires_at`, `expires_in_seconds <= 600`, `has_legacy_unmigrated_nid`) |
| GET | `/api/v1/admin/dropshipping/partners/{profile_id}/nid-urls` | staff (`dropshipping:read`) | — | `DropshipperNidSignedUrlsRead` (`expires_in_seconds <= 600`) |
| GET | `/api/v1/dropshipper/kyc-files/signed` | signed HMAC token (dev/test only; 404 in prod or when R2 is active) | `token` query param | image bytes (`Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`) |

Stable error codes: `kyc_storage_not_configured` (503), `nid_upload_not_allowed` (403), `invalid_kyc_file_type` (422), `kyc_file_too_large` (422), `invalid_kyc_token` (422), `kyc_link_expired` (403).

## Dropship Order Routing & Admin Controls

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/dropshipper/orders/{order_number}/send-to-implesia` | approved dropshipper owner | — | `DropshipOrderDetail` (runs shared guard, fires single `partner-confirmed` Implesia alert; idempotent) |
| POST | `/api/v1/admin/dropshipping/partners/{profile_id}/auto-forward-lock` | staff (`dropshipping:write`) | `AdminAutoForwardLockRequest` (`locked`, `reason` required ≥3 chars when locking) | `AdminDropshipperPartnerRead` (audited) |
| POST | `/api/v1/admin/orders/{order_id}/forward-to-implesia` | staff (`orders:write`) | — | `OrderRead` (audited, `forwarded_source="admin"`, fires single `admin-forwarded` alert) |
| GET | `/api/v1/admin/orders` | staff (`orders:read`) | adds `channel` (`retail` \| `dropship`), `shop` (name or UUID), `partner_status` (`pending_partner` \| `sent_to_implesia` \| `self_fulfilled`) | `AdminOrderList` (`OrderRead` includes `channel`, `fulfillment_owner`, `partner_fulfillment_status`, `sent_to_implesia_at`, `forwarded_source`) |

Stable error codes: `auto_forward_locked` (403), `wallet_limit_exceeded` (422), `active_order_limit_reached` (422), `insufficient_stock` (422).

## Admin Background Scheduler & Expiry Policy (Phase 3B)

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/scheduler/jobs` | staff (`dropshipping:read`) | `limit` (default 30) | `AdminSchedulerOverviewResponse` (`jobs`, `recent_runs`) |
| PATCH | `/api/v1/admin/scheduler/jobs/{job_name}` | staff (`dropshipping:write`) | `ScheduledJobConfigUpdate` (`enabled`, `interval_minutes`, `run_hour_dhaka`, `run_minute_dhaka`) | `ScheduledJobConfigRead` (audited) |
| POST | `/api/v1/admin/scheduler/jobs/{job_name}/run` | staff (`dropshipping:write`) | — | `ScheduledJobRunRead` (manual trigger, audited) |

Stable error code: `partner_orders_on_hold` (403).
## Subscription History, Admin Grant & Launch Free Mode (Phase 4A)

| Method | Path | Access | Request body / Query | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/dropshipper/billing/history` | approved dropshipper owner | optional `event_type` | `PartnerHistoryResponse` (`periods`, `events`) |
| GET | `/api/v1/admin/dropshipping/partners/{profile_id}/history` | staff (`dropshipping:read`) | optional `event_type` | `PartnerHistoryResponse` (`periods`, `events` with plan & actor names) |
| POST | `/api/v1/admin/dropshipping/partners/{profile_id}/subscription/grant` | staff (`dropshipping:write`) | `AdminGrantSubscriptionRequest` (`plan_id`, `billing_cycle`, `duration_days`, `reason` ≥3 chars) | `EffectivePlanResponse` (audited via `DROPSHIPPER_PLAN_GRANTED`) |
| PATCH | `/api/v1/admin/dropshipping/plans/{plan_id}` | staff (`dropshipping:write`) | adds `name_bn`, `description_bn`, `monthly_price_tbd`, `yearly_price_tbd`, `max_templates`, `allow_ad_profit_analytics`, `allow_priority_support`, `is_public`, `highlight_badge` | `DropshipperPlanRead` |
| PATCH | `/api/v1/admin/dropshipping/settings` | staff (`dropshipping:write`) | adds `subscription_grace_days`, `launch_free_mode`, `launch_notice_days` | `DropshippingSettingsRead` (includes `launch_free_ends_at`) |

Stable error codes: `plan_price_tbd` (422), `plan_feature_locked` (403).
## Admin Dropshipper Console (`/api/v1/admin/dropshipping/console/*`)

All endpoints require staff RBAC `dropshipping:read` (GET) or `dropshipping:write` (POST, audited).

- `GET /console/overview` — Full dropshipper console KPIs.
- `GET /console/subscriptions/overview` — Subscription KPIs, MRR estimate, and monthly revenue.
- `GET /console/subscriptions` & `/export.xlsx` — Paginated, sortable, filterable (`plan`, `status`, `expiring_in_days`, `date_from`, `date_to`, `q`) subscriptions directory.
- `GET /console/partners/export.xlsx` — Filterable partner list `.xlsx` export.
- `GET /console/partners/{profile_id}/orders` & `/export.xlsx` — Date-range order counts, rates, source split, and paginated order list.
- `GET /console/partners/{profile_id}/subscription` — Active subscription & full period/payment history.
- `POST /console/partners/{profile_id}/grant-plan` — Grant/extend a partner's plan with reason + audit.
- `GET /console/partners/{profile_id}/wallet` — Balances, ledger, payouts, top-ups, and payout-account change events.
- `GET /console/partners/{profile_id}/events` — Partner account event timeline.
- `GET / POST /console/partners/{profile_id}/notes` — Internal admin notes (audited).
- `GET /console/events` & `/export.xlsx` — Global filterable account event log.
- `GET /console/wallet-adjustments` & `/export.xlsx` — Paginated admin wallet adjustments.
- `GET /console/reports/performance` & `/export.xlsx` — Partner performance report (sortable, filterable).
- `GET /console/reports/inventory-demand` & `/export.xlsx` — Dropship catalog inventory demand report.
## Dropship Inventory Reports & Catalog Excel Import (`/api/v1/admin/dropshipping/inventory/*`)

All endpoints require RBAC `dropshipping:read` (GET) or `dropshipping:write` (POST, audited).

- `GET /demand-vs-stock` & `/demand-vs-stock/export.xlsx` — Demand vs stock report with filters (`date_from`, `date_to`, `category`, `partner_id`, `dropship_only`, `lead_days`, `q`).
- `GET /partner-products` & `/partner-products/export.xlsx` — Per-partner product breakdown (units, revenue, wholesale, profit, RTO).
- `GET /held-orders` & `/held-orders/export.xlsx` — Awaiting-partner orders currently holding stock.
- `GET /catalog-import/template.xlsx` — Blank `.xlsx` template for dropship catalog updates.
- `POST /catalog-import/preview` — Upload `.xlsx` and validate every row before saving.
- `POST /catalog-import/confirm` — Apply validated rows atomically and store undo snapshot.
- `GET /catalog-import/batches` — List recent confirmed import batches.
- `POST /catalog-import/batches/{batch_id}/undo` — One-click undo restoring previous values.
## Phase 4B — Dropshipper Portal UX (`/api/v1/dropshipper/*`)

All endpoints require an authenticated, approved dropshipper.

- `GET /api/v1/dropshipper/onboarding` — 7-step onboarding checklist + progress + `help_video_url`.
- `POST /api/v1/dropshipper/onboarding/dismiss` — Dismiss checklist.
- `POST /api/v1/dropshipper/onboarding/mark-shared` — Mark store link shared.
- `GET /api/v1/dropshipper/catalog/{product_id}` — Read-only approved-partner catalog product detail (accepts UUID or slug; returns gallery, variants, description, highlights, specs, pricing/fees, verified badge, and warranty terms; never exposes `cost_price` or `supplier_id`).
- `POST /api/v1/dropshipper/catalog/bulk-add` — Bulk add Implesia catalog products to store.
- `POST /api/v1/dropshipper/orders/bulk-confirm` — Bulk confirm & send `pending_partner` orders.
- `GET /api/v1/dropshipper/billing/history` — Partner's payment & wallet subscription history.
- `GET / POST /api/v1/dropshipper/wallet/payout-account-change` — List/submit payout account change requests.
## `admin/dropshipping` — Phase 6A Admin Automation

| Method | Path | Access | Notes |
| --- | --- | --- | --- |
| POST | `/api/v1/admin/dropshipping/catalog/pricing-rules/preview` | `dropshipping:write` | Preview wholesale & min-sell diff + missing-cost warnings. Viewers receive `403`. |
| POST | `/api/v1/admin/dropshipping/catalog/pricing-rules/apply` | `dropshipping:write` | Apply pricing rule, save undo batch, audited |
| POST | `/api/v1/admin/dropshipping/catalog/bulk-toggle` | `dropshipping:write` | Bulk enable/disable dropshipping + undo batch |
| GET | `/api/v1/admin/dropshipping/catalog/batches` | `dropshipping:read` | Recent catalog change batches |
| POST | `/api/v1/admin/dropshipping/catalog/batches/{batch_id}/undo` | `dropshipping:write` | One-click restore of previous values, audited |
| GET | `/api/v1/admin/dropshipping/payouts/export.xlsx` | `dropshipping:read` | Pending payout batch `.xlsx` (bKash/Nagad/Rocket/Bank + blank `trx_id`) |
| POST | `/api/v1/admin/dropshipping/payouts/bulk-paid/preview-xlsx` | `dropshipping:write` | Validate uploaded `.xlsx` before confirm |
| POST | `/api/v1/admin/dropshipping/payouts/bulk-paid` | `dropshipping:write` | Atomic bulk mark-paid with per-row TrxID, audited & notified |
| POST | `/api/v1/admin/dropshipping/risk/evaluate-auto-suspend` | `dropshipping:write` | Evaluate auto-suspend RTO threshold (no-op when `auto_suspend_enabled=false`) |


## Phase 0 (MP00) — CMS Dropshipping Menu Link Endpoints (2026-12-06)

| Method | Path | Auth | Body / Query | Response |
| --- | --- | --- | --- | --- |
| GET | `/api/v1/admin/site/header/dropshipping-status` | Staff (`cms:read`) | — | `DropshippingMenuStatus` (header/footer presence, labels, `show_home_dual_strip`) |
| POST | `/api/v1/admin/site/header/add-dropshipping-link` | Staff (`cms:write`, audited) | `{ label?: string }` | `HeaderDropshippingLinkResult` (`added`, `already_present`, `was_default`, `header`) |
| POST | `/api/v1/admin/site/header/undo-dropshipping-link` | Staff (`cms:write`, audited) | `{ restore_default?: bool }` | `HeaderAdmin` |
| POST | `/api/v1/admin/site/footer/add-dropshipping-link` | Staff (`cms:write`, audited) | `{ label?: string }` | `FooterDropshippingLinkResult` (`added`, `already_present`, `was_default`, `section_title`, `footer`) |
| POST | `/api/v1/admin/site/footer/undo-dropshipping-link` | Staff (`cms:write`, audited) | `{ restore_default?: bool }` | `FooterAdmin` |

## Store Product Compare-At (MRP) Validation (Phase 9C)
- `POST /api/v1/dropshipper/store/products/import` and `PATCH /api/v1/dropshipper/store/products/{store_product_id}` accept optional `compare_at_price` (nullable integer `>= 0`). When provided, `compare_at_price` must be `>= selling_price`; otherwise returns `422` (`compare_at_below_selling_price`).
