# Implesia Mart — Dropshipping Milestone C Master Plan & Phase Prompts (Phases 38–41)

> **Date:** 2026-11-29
> **Scope:** Hybrid Partner SaaS Upgrade (External Products + Dropshipper Offline Orders + 1-Click `"Confirm & Send to Implesia"` + Full Storefront CMS Navbar/Footer + Single-Product Landing Page Funnel + Incomplete Checkout Recovery + Daily Ad-Spend True Net Profit + Dynamic Subscription Plans & Soft Downgrade + Public `/dropshipping` Pricing Page + Admin-Grade `#0b5e56`/`#2bc0b5` Dropshipper Portal + Admin 360° Partner Overview).
> **Baseline Already Built (`feat/dropshipping-milestone-a`):**
> - Backend: Migrations `0118_dropshipping_core.py` (Milestone A) & `0119_dropshipper_storefronts.py` (Milestone B).
> - Frontend: `/admin/dropshipping/*`, `/dropshipper/*`, `/dropshipper/storefront`, and `/s/[slug]/**`.
> **Production Safety Rule:** Live business is running. Every migration MUST be 100% additive (`0120`, `0121`) with ZERO regressions to retail orders, checkout, cart, Steadfast, or P&L when `dropshipper_id IS NULL`.

---

## Architecture & Business Rules Summary

1. **2-Mode Dropshipping:**
   - **Implesia Mart Products (`allow_dropshipping=True`):** Unlimited & 0% commission across all plans (Implesia earns wholesale margin `dropship_price - cost_price`).
   - **Partner's Own / External Products (`dropshipper_external_products`):** Added cleanly via Direct Form (plan-limited on Free, expanded on Growth and Business). Mixed carts split cleanly into `fulfillment_owner="implesia"` vs `fulfillment_owner="partner"`.
2. **1-Click Fulfillment Flow:**
   - Storefront orders land as `pending_partner` (with Steadfast Fraud Check) so partner can verify and click **`Confirm & Send to Implesia`** (or enable `auto_forward_orders=True` in settings for trusted high-volume sellers).
   - Offline Orders (`Create Offline Order`) support both Implesia products (`Send to Implesia Now`) and External products (`self_fulfilled`).
3. **Dynamic SaaS Subscription Plans (Admin-Configurable):**
   - **Starter (Free — `৳0`):** Unlimited Implesia products, up to 5 external products, 30 monthly offline orders, 3 templates, Meta Pixel + GA4.
   - **Growth (`৳499/mo` or `৳4,990/yr`):** Up to 100 external products, unlimited offline orders, Single-Product Landing Page Funnel (`/s/[slug]/lp/[productSlug]`), Incomplete Checkout Recovery, Server-Side Meta CAPI + GTM, hide `"Powered by Implesia"`.
   - **Business (Scale — `৳999/mo` or `৳9,990/yr`):** Unlimited external products, custom domain ready, own courier API ready, TikTok Pixel, priority support.
   - **Billing & Soft Downgrade:** Pay via 1-Click Wallet Auto-Pay/Auto-Renew OR manual bKash/Bangla QR + TrxID approval. Automated **7d / 3d / 1d** expiry warnings (In-App + WS + Web Push), **3-day Grace Period**, then **Soft Downgrade to Starter (Free)** — NEVER lock accounts or block Implesia orders / wallet withdrawals!
4. **Dropshipper Dashboard UX Standard:**
   - Match Implesia Mart Admin Dashboard's exact SaaS density, polish, and collapsible multi-page sidebar using Implesia Mart brand primary colors (`--color-primary-ink: #0b5e56`, `--color-primary: #2bc0b5`, `--color-primary-container: #d6f7f5`).
5. **Public Discovery Funnel:**
   - Public SEO page at `/dropshipping` fetching live plans from `GET /api/v1/public/dropshipping/plans`, linked from Header, Footer, and User Dropdown.

---

## Phase 38 — Backend Hybrid Partner SaaS (`0120`)

```text
Execute Phase 38 in implesia-mart-backend (Dropshipping Milestone C — Part 1: External Products, Dropshipper Offline Orders, 1-Click "Send to Implesia", Incomplete Checkout Recovery, Ad-Spend Analytics & Full Storefront CMS):

CRITICAL PRODUCTION SAFETY MANDATE (LIVE RUNNING BUSINESS):
- 100% ADDITIVE migration ONLY (`0120_dropshipping_hybrid_saas.py`; verify `uv run alembic heads` first and chain cleanly onto `0119`; use `op.f()` constraint naming).
- NEVER alter, drop, or break existing retail storefront, checkout, cart, Steadfast webhook, or P&L behavior when `dropshipper_id IS NULL`.
- Strict tenant isolation: EVERY `/api/v1/dropshipper/*` query MUST filter by `current_user.id` and NEVER expose internal `cost_price`, `supplier_id`, or `meta_capi_token`.

1. Additive Migration (`0120_dropshipping_hybrid_saas.py`):
   - `dropshipper_profiles`: add `auto_forward_orders` (`Boolean`, default `False`, server_default `false`).
   - `dropshipper_stores`: add nullable JSONB/JSON columns `navbar_config`, `footer_config`, and `pages_config` (About, FAQ, Return Policy, Privacy Policy).
   - `orders`: add additive nullable columns:
     * `fulfillment_owner` (`String(16)`, nullable — `'implesia' | 'partner'`; NULL on retail/legacy rows = `'implesia'`)
     * `partner_fulfillment_status` (`String(24)`, nullable — `'pending_partner' | 'sent_to_implesia' | 'self_fulfilled'`)
     * `sent_to_implesia_at` (`DateTime(timezone=True)`, nullable)
   - Create `dropshipper_external_products` (Partner's own/external products):
     * `id` (UUID PK), `dropshipper_id` (FK `users.id`, indexed), `store_id` (FK `dropshipper_stores.id`, `ondelete="CASCADE"`, indexed),
     * `title` (String(200)), `slug` (String(220)), `description` (Text, default `""`),
     * `price` (Integer, CHECK `>= 0`), `compare_at_price` (Integer, nullable, CHECK `>= 0`), `cost_price` (Integer, nullable, CHECK `>= 0`),
     * `stock` (Integer, default `0`, CHECK `>= 0`), `weight_grams` (Integer, default `500`, CHECK `>= 0`), `sku` (String(64), default `""`),
     * `image_urls` (JSONB/JSON, default `[]`), `variants_json` (JSONB/JSON, default `[]`),
     * `is_featured` (Boolean, default `False`), `is_active` (Boolean, default `True`), `TimestampMixin`, `UniqueConstraint("store_id", "slug")`.
   - Create `dropshipper_incomplete_orders` (Abandoned Checkout Recovery):
     * `id` (UUID PK), `store_id` (FK `dropshipper_stores.id`, `ondelete="CASCADE"`, indexed), `dropshipper_id` (FK `users.id`, indexed),
     * `customer_name` (String(160), default `""`), `phone` (String(24), indexed), `district` (String(80), default `""`), `area` (String(120), default `""`), `address` (String(500), default `""`),
     * `items_json` (JSONB/JSON), `estimated_total` (Integer, default `0`), `source_path` (String(200), default `""`),
     * `status` (`'open' | 'contacted' | 'converted' | 'dismissed'`, default `'open'`), `converted_order_number` (String(32), nullable), `TimestampMixin`.
   - Create `dropshipper_ad_spends` (Daily Ad Spend for True Net Profit):
     * `id` (UUID PK), `dropshipper_id` (FK `users.id`, indexed), `spend_date` (`Date`, indexed), `platform` (`'meta' | 'tiktok' | 'google' | 'other'`), `amount_bdt` (`Integer`, CHECK `>= 0`), `note` (`String(250)`, default `""`), `TimestampMixin`.

2. External Products, Full Storefront CMS & Safe Mixed-Cart Split:
   - Partner CRUD `/api/v1/dropshipper/external-products` (`GET`, `POST`, `PATCH /{id}`, `DELETE /{id}`, `POST /upload-image`).
   - Extend `/api/v1/dropshipper/store` & `/api/v1/public/stores/{slug}` to return/save `navbar_config`, `footer_config`, `pages_config`, and list BOTH imported Implesia products (`source_type="implesia"`) and active External products (`source_type="external"`).
   - On `/public/stores/{slug}/orders`: if an order mixes `implesia` and `external` items, split cleanly into separate sub-orders (`fulfillment_owner="implesia"` vs `fulfillment_owner="partner"`) so Implesia warehouse stock and wallet accounting NEVER mix!

3. 1-Click `"Confirm & Send to Implesia"` & Dropshipper Offline Orders:
   - Storefront Implesia orders: if `profile.auto_forward_orders=True`, set `partner_fulfillment_status="sent_to_implesia"` immediately; otherwise set `partner_fulfillment_status="pending_partner"` so partner can verify via Steadfast Fraud Check first.
   - `POST /api/v1/dropshipper/orders/{number}/send-to-implesia` (`RequireApprovedDropshipper`): validates ownership, stock, tier cap, negative wallet limit, transitions to `sent_to_implesia` (`sent_to_implesia_at=now`), and triggers Admin `order.new` WS/Push alert.
   - Ensure Admin `/admin/orders/ready-to-pack` only queues dropship orders where `partner_fulfillment_status == "sent_to_implesia"` (keeping all retail & legacy NULL orders untouched!).
   - `POST /api/v1/dropshipper/orders/offline` (supports Implesia products with `send_to_implesia_now: bool` OR External products with `fulfillment_owner="partner"`) + `PATCH /api/v1/dropshipper/orders/{number}/self-status` for self-fulfilled orders.

4. Incomplete Orders, Ad-Spend Analytics & Admin 360° Partner Overview:
   - `POST /api/v1/public/stores/{slug}/incomplete-checkout` (rate-limited; upserts open record by `(store_id, phone)` within 24h; auto-marks `converted` when that phone places an order).
   - `GET/PATCH /api/v1/dropshipper/incomplete-orders` (`RequireApprovedDropshipper`).
   - `GET/POST/DELETE /api/v1/dropshipper/analytics/ad-spend` & `GET /api/v1/dropshipper/analytics/overview` (`Gross Profit - RTO Deductions - Ad Spend = True Net Profit`).
   - `GET /api/v1/admin/dropshipping/partners/{profile_id}/overview` (`require_module_access("dropshipping", "read")`): full 360° partner summary (store link/status, active plan, Implesia vs External order split, wholesale revenue generated for Implesia, RTO %, wallet summary, top products).

5. Verification:
   - Write pytest suite `tests/test_dropshipping_phase38.py` covering migration `0120`, external products, mixed-cart split, 1-click `send-to-implesia`, incomplete checkout capture/conversion, ad-spend net profit, Admin 360° overview, AND run existing retail order tests (`tests/test_orders.py`) to verify ZERO retail regressions.
   - Run `uv run alembic heads` (single head `0120`), `uv run ruff check .`, `uv run mypy app`, and `uv run pytest`.
```

---

## Phase 39 — Backend Dynamic SaaS Subscription Plans (`0121`)

```text
Execute Phase 39 in implesia-mart-backend (Dropshipping Milestone C — Part 2: Dynamic SaaS Subscription Plans, Public Pricing Endpoint, Wallet Auto-Pay/Auto-Renew, bKash/QR Manual Upgrade, 7/3/1-Day Warnings, 3-Day Grace & Soft Downgrade):

CRITICAL BUSINESS & SAFETY RULES:
- 100% ADDITIVE migration (`0121_dropshipping_subscription_plans.py`, `down_revision="0120"`, `op.f()` constraint naming).
- NEVER lock a dropshipper's account or block their Implesia Mart dropship orders / wallet withdrawals when a paid plan expires! After expiry + 3-day Grace Period, perform a **Soft Downgrade** to `starter` (Free) keeping all existing data intact while cleanly gating only paid-tier features until renewed.

1. Additive Migration (`0121_dropshipping_subscription_plans.py`):
   - Create `dropshipper_plans` (Admin-editable, seeded with 3 defaults):
     * `id` (UUID PK), `slug` (`'starter' | 'growth' | 'business'`, unique), `name`, `description`,
     * `monthly_price` (`0`, `499`, `999`), `yearly_price` (`0`, `4990`, `9990`),
     * `max_external_products` (`5`, `100`, `None`), `max_monthly_offline_orders` (`30`, `None`, `None`),
     * `allow_landing_funnel` (`False`, `True`, `True`), `allow_incomplete_recovery` (`False`, `True`, `True`),
     * `allow_capi_and_gtm` (`False`, `True`, `True`), `allow_custom_domain` (`False`, `False`, `True`),
     * `allow_own_courier_api` (`False`, `False`, `True`), `hide_powered_by` (`False`, `True`, `True`),
     * `is_active` (`True`), `sort_order` (`1`, `2`, `3`), `TimestampMixin`.
   - Create `dropshipper_subscriptions`:
     * `id`, `dropshipper_id` (unique FK `users.id`, `ondelete="CASCADE"`), `plan_id` (FK `dropshipper_plans.id`),
     * `billing_cycle` (`'monthly' | 'yearly'`), `status` (`'active' | 'grace' | 'expired'`), `auto_renew` (`Boolean`, default `True`),
     * `current_period_start`, `current_period_end`, `grace_ends_at`, `warned_7d_at`, `warned_3d_at`, `warned_1d_at` (DateTime tz, nullable), `TimestampMixin`.
   - Create `dropshipper_plan_payment_requests`:
     * `id`, `dropshipper_id`, `plan_id`, `billing_cycle`, `amount`, `payment_method`, `sender_number`, `transaction_id`, `status` (`'pending' | 'approved' | 'rejected'`), `admin_note`, `processed_by`, `processed_at`, `TimestampMixin`.
   - Widen `dropshipper_wallet_transactions.entry_type` CHECK constraint to include `'subscription_payment'`.

2. Subscription Lifecycle, Auto-Renew & Warning Engine (`app/services/dropship_subscription_service.py`):
   - `resolve_effective_plan(db, dropshipper_id)`:
     * Lazily checks active subscription:
       - Within 7d / 3d / 1d of `current_period_end`: stamp `warned_*_at` once and send in-app notification + WS + Web Push (`"Your <Plan> plan expires in X day(s) — renew to keep paid plan features active"`).
       - Past `current_period_end`:
         * If `auto_renew=True` and `profile.available_balance >= renewal_price`: atomically lock profile (`SELECT ... FOR UPDATE`), debit wallet (`idempotency_key=f"sub_renew:{sub.id}:{period_end.date()}"`), extend period (+30d / +365d), reset warning timestamps, and notify dropshipper!
         * Else if `now <= grace_ends_at` (3 days after expiry): set `status="grace"` (features stay active with warning banner).
         * Else (`now > grace_ends_at`): set `status="expired"` and return `starter` (Free) plan limits (Soft Downgrade!).
     * Returns `{ plan, subscription, in_grace_period, days_remaining, usage: { external_products_count, monthly_offline_orders_count } }`.
   - Wire clean plan feature gates into:
     * `POST /api/v1/dropshipper/external-products` (`max_external_products`)
     * `POST /api/v1/dropshipper/orders/offline` (`max_monthly_offline_orders`)
     * `GET /api/v1/dropshipper/incomplete-orders` (`allow_incomplete_recovery`)
     * `PATCH /api/v1/dropshipper/store/seo-tracking` (`allow_capi_and_gtm` for `meta_capi_token` & `gtm_id`; keep basic Meta Pixel & GA4 free!).
     * Include `plan_features` (`allow_landing_funnel`, `hide_powered_by`) on `GET /api/v1/public/stores/{slug}` so the live storefront enforces them cleanly.

3. Public, Dropshipper & Admin Plan Endpoints:
   - **Public (Unauthenticated, 60s Redis cached, invalidated on Admin plan update):**
     * `GET /api/v1/public/dropshipping/plans` — returns active plans ordered by `sort_order` for the public `/dropshipping` pricing page.
   - **Dropshipper (`/api/v1/dropshipper/billing/*`):**
     * `GET /plans`, `GET /subscription`, `POST /subscribe-wallet` (instant atomic wallet debit + activation), `POST /manual-payment` (bKash/Bangla QR + TrxID), `GET /manual-payments`, `PATCH /auto-renew`.
   - **Admin (`/api/v1/admin/dropshipping/plans/*` & `/plan-payments/*`, `require_module_access("dropshipping", ...)`):**
     * `GET /plans`, `PATCH /plans/{id}` (invalidates public cache), `GET /plan-payments`, `POST /plan-payments/{id}/approve` (activates plan + notifies partner + audit log), `POST /plan-payments/{id}/reject`.

4. Verification:
   - Write pytest tests in `tests/test_dropshipping_plans.py` covering public plans API, wallet instant subscribe, wallet auto-renew, 7/3/1-day warning dedup, 3-day grace period, soft downgrade (confirming Implesia orders & wallet withdrawals still work while >5th external product is gated), and manual bKash approval.
   - Run `uv run alembic heads` (single head `0121`), `uv run ruff check .`, `uv run mypy app`, and `uv run pytest`.
```

---

## Phase 40 — Frontend Admin-Grade Dropshipper Portal (`#0b5e56` / `#2bc0b5`) & Public `/dropshipping` Page

```text
Execute Phase 40 in implesia-mart (Dropshipping Milestone C — Part 3: Upgrade `/dropshipper/*` Portal to Full Implesia Mart Admin Dashboard Quality + Public `/dropshipping` Landing & Dynamic Plans Page):

CRITICAL DESIGN & SAFETY MANDATE:
- Zero changes to existing retail `/products`, `/checkout`, or `/admin` flows.
- Upgrade `app/dropshipper/_components/dropshipper-shell.tsx` to match the **exact visual polish, layout density, sticky top bar, card design, and collapsible multi-page sidebar of `app/admin/_components/admin-shell.tsx`**.
- Use Implesia Mart's exact brand primary colors (`--color-primary-ink: #0b5e56`, `--color-primary: #2bc0b5`, `--color-primary-container: #d6f7f5`) for active nav items, primary CTAs, KPI accents, and badges. 100% English UI, crisp mobile + desktop responsiveness.

1. Public Dropshipping Landing & Dynamic Plans Page (`app/(client)/dropshipping/page.tsx`):
   - SEO-optimized `generateMetadata()` ("Dropshipping in Bangladesh — Free Website & ৳0 Capital | Implesia Mart").
   - Fetches live plans from `GET /api/v1/public/dropshipping/plans` (zero hardcoded prices!).
   - Sections:
     * **Hero:** Bold value prop ("Start Dropshipping With ৳0 Capital & Get a Free Branded Website"), CTAs **"Start Free Now"** (`/dropshipper/apply`) & **"View Plans"** (`#plans`).
     * **How It Works (4 Steps):** Free Sign Up & KYC → Customize Free Website (3 Templates) → Sell Implesia or Own Products → Fast bKash/Nagad/Bank Payouts (T+3).
     * **Live Dynamic Plans & Comparison (`#plans`):** Monthly / Yearly (`Save 2 Months`) switcher, cards for `Starter (Free)`, `Growth (Popular)`, `Business (Best value)`, full comparison table, and **"Get Started"** buttons linking to `/dropshipper/apply?plan=<slug>`.
     * **3 Templates + 1-Page Landing Funnel Preview** + **FAQ Accordion**.
   - Add clean `"Dropshipping"` link to default storefront navigation (`lib/header-view.ts`, `lib/footer-view.ts`) and ensure `/dropshipper/apply` reads optional `?plan=` query param.

2. Collapsible Multi-Page Sidebar (`app/dropshipper/_config/nav.ts` & `DropshipperShell`):
   - Organize sidebar into Admin-style collapsible groups with multiple focused pages:
     * **Overview:** `Dashboard` (`/dropshipper`)
     * **Order Management:** `All Orders` (`/dropshipper/orders`), `Create Offline Order` (`/dropshipper/orders/new`), `Incomplete Orders` (`/dropshipper/orders/incomplete` — live open badge)
     * **Product Management:** `Implesia Catalog` (`/dropshipper/catalog`), `My Store Products` (`/dropshipper/products`), `Add External Product` (`/dropshipper/products/new`)
     * **Website CMS:** `Templates & Theme` (`/dropshipper/storefront`), `Navbar & Footer` (`/dropshipper/storefront/navigation`), `Sections & Pages` (`/dropshipper/storefront/sections`), `SEO & Tracking` (`/dropshipper/storefront/seo`)
     * **Finance & Growth:** `Wallet & Payouts` (`/dropshipper/wallet`), `Profit & Ad-ROAS` (`/dropshipper/analytics`), `Subscription & Plans` (`/dropshipper/billing` — active Plan pill)
     * **Support & Settings:** `Support Chat` (`/dropshipper/messages`), `Shop Settings` (`/dropshipper/settings`)
   - Top header bar shows: Active Plan badge, Live Store button, Expiry / 3-Day Grace Period warning banner (with 1-click `Renew Now` CTA when <= 7 days or in grace), and Notification bell.

3. Build & Upgrade All Dropshipper Workspace Pages:
   - **`/dropshipper` (Executive Dashboard):** 6-card KPI strip (`Available Balance`, `Pending Profit (T+3)`, `True Net Profit`, `Active Orders`, `Delivered & RTO %`, `Store Products`), Implesia vs External split bar, Tier progress bar, Recent Orders table.
   - **`/dropshipper/orders`:** Filter tabs (`All`, `Pending Confirmation`, `Sent to Implesia`, `Self-Fulfilled`, `Delivered`, `Returned`), Steadfast Fraud Check pill, prominent `#0b5e56` **`Confirm & Send to Implesia`** button on `pending_partner` orders, Live Fulfillment Stepper, and White-Label Invoice preview.
   - **`/dropshipper/orders/new`:** Offline order creator supporting Implesia products (`Send to Implesia Now` toggle) + External products, live Profit Calculator, Fraud Check, and Weight-Based Delivery quote.
   - **`/dropshipper/orders/incomplete`:** Abandoned Checkout list with `Call` / `WhatsApp` / `Convert to Offline Order` / `Dismiss` (clean Upgrade prompt if on Starter plan).
   - **`/dropshipper/products` & `/dropshipper/products/new`:** Unified product table (`#`, checkbox, thumbnail, `Implesia` vs `External` badge, Selling Price, Stock, 1-click **"Copy Funnel Link"** `/s/<slug>/lp/<product-slug>`) + Direct Add/Edit form for External Products with live plan quota meter (`X / 5 used`).
   - **Website CMS Sub-Pages (`/dropshipper/storefront/*`):** Dedicated focused pages for `Templates & Theme`, `Navbar & Footer`, `Sections & Pages` (Hero slider, sections order, About/FAQ/Policies), and `SEO & Tracking` (Meta Pixel, CAPI, GTM, GA4, TikTok, Search Console).
   - **`/dropshipper/analytics`:** Daily FB/TikTok Ad Spend log + True Net Profit (`Gross Profit - RTO - Ad Spend`).
   - **`/dropshipper/billing`:** 3 dynamic Plan cards, Monthly/Yearly toggle, **1-Click Pay from Wallet**, **bKash / Bangla QR (TrxID)** modal, Auto-Renew switch, and Payment History.
   - **`/dropshipper/settings`:** Add `"Auto-Forward Store Orders to Implesia"` toggle.

4. Verification:
   - Run `npm run typecheck`, `npm run lint`, `npm test`, and `npm run build`.
```

---

## Phase 41 — Live Storefront CMS Upgrade, Single-Product Landing Page Funnel & Admin 360° Partner + Plans Desk

```text
Execute Phase 41 in implesia-mart (Dropshipping Milestone C — Part 4: Live Multi-Tenant Storefront CMS, High-Converting Single-Product Landing Page Funnel, Silent Abandoned Cart Capture & Admin 360° Partner / Plans Management):

CRITICAL SAFETY MANDATE:
- Zero changes to Implesia Mart main storefront (`/`, `/products`, `/checkout`).
- All `/s/[slug]/**` routes stay 100% brand-isolated to the dropshipper and compile cleanly for Cloudflare Workers (`npm run build:vinext`).

1. Live Multi-Tenant Storefront CMS Upgrade (`/s/[slug]/**`):
   - Render partner's dynamic **`navbar_config`** (custom menu items, announcement bar, logo), **`footer_config`** (about, quick links, phone, WhatsApp, social icons, copyright; hide `"Powered by Implesia"` when `plan_features.hide_powered_by=True`), and **`pages_config`** (`/s/[slug]/about`, `/s/[slug]/faqs`, `/s/[slug]/policies`).
   - Render BOTH imported Implesia products and partner's External products seamlessly across all 3 templates (`Modern Tech`, `Minimal Boutique`, `Flash Deal`).
   - **Single-Product Landing Page Funnel (`app/s/[slug]/lp/[productSlug]/page.tsx`):**
     * Purpose-built for Bangladesh Facebook Sales Ads:
       - Distraction-free branded header (Shop Logo + Call/WhatsApp button).
       - Hero gallery/video, bold headline, discount pill (`compare_at_price`), trust strip (Cash on Delivery, Fast Delivery, Warranty/Quality), and sticky mobile `"Order Now"` scroll CTA.
       - Benefit bullets + full specs/description + reviews.
       - **Embedded Direct COD Order Form at the bottom of the same page** (variant + qty, Name, 11-digit Phone, District → Thana autocomplete, Address, live server quote with Weight-Based Delivery, instant Confirm Order → fires Meta Pixel + CAPI `Purchase` with matching `eventID`!).
     * If partner's active plan has `allow_landing_funnel=False`, gracefully redirect to `/s/[slug]/products/[productSlug]`.
   - **Silent Incomplete Checkout Auto-Capture:**
     * On `/s/[slug]/checkout` and `/s/[slug]/lp/[productSlug]`: once shopper enters a valid 11-digit BD phone number, debounce 1.5s and fire non-blocking `POST /api/v1/public/stores/{slug}/incomplete-checkout` (never shows errors or slows typing).

2. Admin 360° Partner Inspector & Dynamic Subscription Plans Desk (`/admin/dropshipping/*`):
   - Add **`Plans & Subscriptions`** (`/admin/dropshipping/plans`) under `Dropshipping` in `app/admin/_config/nav.ts`:
     * Tab 1 — **Plans Editor:** Edit prices (`monthly_price`, `yearly_price`), `max_external_products`, `max_monthly_offline_orders`, and feature toggles for `Starter`, `Growth`, and `Business` live.
     * Tab 2 — **Manual Plan Payments Queue:** Review pending bKash/Bangla QR TrxID upgrade submissions with 1-click `Approve` or `Reject`.
   - Build **`/admin/dropshipping/partners/[id]/page.tsx` (360° Dropshipper Inspector):**
     * Clicking any partner row on `/admin/dropshipping/partners` opens their full executive overview:
       - Shop profile, Live Storefront URL, Active Subscription Plan + expiry, Tier badge, KYC/NID docs.
       - Financial KPIs: Total Wholesale Revenue generated for Implesia Mart, Implesia Orders vs External Orders count, Delivered / Returned / RTO %, Wallet Available / Pending / Withdrawn.
       - Recent Orders table, Wallet Ledger preview, and Quick Admin Actions (`Approve`, `Suspend`, `Adjust Wallet`).

3. Verification:
   - Add unit tests covering Landing Funnel quote/order helpers, incomplete-checkout phone debounce, and plan feature gate helpers.
   - Run `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`, and `npm run build:vinext` (confirming Cloudflare Workers build stays 100% green!).
```
