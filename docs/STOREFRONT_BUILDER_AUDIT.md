# Storefront Builder & Partner Portal Audit (Phase 5 / Template Phase 0)

Date: 2026-12-06 | Branch: `docs/mp05-storefront-audit` | Scope: Read-only audit across `implesia-mart-backend` (`7d0a37d`) and `implesia-mart` (`b7f0354`). No functional code changes.

---

## 1. Current Architecture Map

### 1.1 Backend Data Model
- **`dropshipper_stores`** (`app/models/dropshipper_store.py:42-105`):
  - Unique per partner (`dropshipper_id`, `profile_id`, `slug`).
  - `is_published` (`bool`, default `false`), `published_at` (`timestamptz | null`).
  - `template_id` (`VARCHAR(32)`, DB `CHECK` constraint `IN ('modern_tech', 'minimal_boutique', 'flash_deal')`, default `'modern_tech'`).
  - Non-null JSON/JSONB columns: `theme_config`, `brand_config`, `hero_config`, `sections_config` (list).
  - Nullable JSON/JSONB columns (added later, untyped `dict | None` on `PATCH /store`): `navbar_config`, `footer_config`, `pages_config`.
  - SEO & Tracking columns: `seo_title`, `seo_description`, `seo_og_image_url`, `google_site_verification`, `bing_site_verification`, `meta_pixel_id`, `meta_capi_token`, `meta_test_event_code`, `gtm_id`, `ga4_measurement_id`, `tiktok_pixel_id`.
- **`dropshipper_store_slug_redirects`** (`app/models/dropshipper_store.py:107-123`): maps historical `slug` (PK) → `store_id` for permanent `301` redirects.
- **`dropshipper_store_products`** (`app/models/dropshipper_store.py:126-166`): imported Implesia wholesale products (`store_id`, `product_id`, `custom_title`, `selling_price`, `compare_at_price`, `is_featured`, `is_active`, `sort_order`).
- **`dropshipper_external_products`** (`app/models/dropshipper_hybrid.py`): partner's own self-fulfilled products (`image_urls` JSON list, `selling_price`, `compare_at_price`, `slug`, `is_active`).
- **`dropshipper_plans`** (`app/models/dropshipper_subscription.py`): current storefront-related entitlement columns are `max_templates` (`int | None`, Starter = `1`, Growth/Business = `NULL`), `allow_landing_funnel`, `allow_capi_and_gtm`, `allow_custom_domain`, `hide_powered_by`.

### 1.2 Partner & Public Storefront APIs
- **Partner Builder** (`app/api/v1/endpoints/dropshipper_store.py`, mounted under `/api/v1/dropshipper`):
  - `GET /store`, `GET /store/readiness`, `POST /store/publish`, `POST /store/unpublish`
  - `GET /store/preview`, `GET /store/preview/products`, `GET /store/preview/products/{product_slug}`
  - `PATCH /store` (slug + 301 redirect creation, `template_id`, `theme_config`, `brand_config`, `hero_config`, `sections_config`, `navbar_config`, `footer_config`, `pages_config`, `is_published`)
  - `PATCH /store/seo-tracking` (SEO + Meta Pixel/CAPI/GTM/GA4/TikTok)
  - `POST /store/media` (multipart upload for `hero_banner | mobile_banner | logo | favicon | og_image` → stored via `image_storage.store_image(data, folder="dropshippers")` returning `/media/dropshippers/...`)
  - `GET/POST /store/products`, `PATCH/DELETE /store/products/{store_product_id}`
- **Public Storefront** (`app/api/v1/endpoints/public_stores.py`, mounted under `/api/v1/public/stores`):
  - `GET /{slug}` → `PublicStorefrontRead` (or `301` with `X-Store-Redirect-Slug` on historical slug, `404` when unpublished)
  - `GET /{slug}/products` → merged Implesia + external active products (`PublicStoreProductListResponse`)
  - `GET /{slug}/products/{product_slug}` → `PublicStoreProductRead`
  - `POST /{slug}/orders/quote`, `POST /{slug}/orders` (Turnstile-verified), `POST /{slug}/incomplete-checkout`

### 1.3 Plan Gating (Backend Enforcement)
- `update_my_store` (`app/services/dropshipper_store_service.py:647-658`): blocks switching `template_id` away from `modern_tech` when `eff.plan.max_templates <= 1` (`403 plan_feature_locked`).
- `update_my_store_seo_tracking`: gates `meta_capi_token` / `gtm_id` via `allow_capi_and_gtm`.
- `publish_my_store`: checks `evaluate_publish_readiness` (approved, not suspended, not on plan hold, ≥1 active product, `shop_name` & `shop_phone` set).
- **Gap**: `navbar_config`, `footer_config`, and `pages_config` accept raw untyped `dict[str, Any] | None` without schema or link/HTML sanitization.

### 1.4 Frontend Routes, Data Flow & Template Rendering (`implesia-mart`)
- **Public Layout** (`app/s/[slug]/layout.tsx`): `generateMetadata` + layout both call `cache()`-wrapped `getPublicStorefrontResult(slug)` (`cache: "no-store"`, 6s timeout). Applies CSS variables via `storeThemeStyle(store.theme_config)`, mounts `StoreTrackingScripts`, `StoreCartProvider`, `StoreHeader`, `StoreFooter`, `FloatingWhatsAppButton`.
- **Store Home** (`app/s/[slug]/page.tsx`, `force-dynamic`): sequentially fetches `getPublicStorefrontResult(slug)` then `getPublicStoreProducts(slug, { pageSize: 60 })`, then switches on `store.template_id` across 3 hardcoded JSX templates (`modern-tech.tsx`, `minimal-boutique.tsx`, `flash-deal.tsx`).
- **Store PDP** (`app/s/[slug]/products/[productSlug]/page.tsx`, `force-dynamic`): fetches store + `getPublicStoreProduct(slug, productSlug)`, emits `Product` JSON-LD, renders `StoreProductDetail`.
- **Other `/s/[slug]` routes**: `checkout`, `lp/[productSlug]` (gated by `allow_landing_funnel`), `order-status`, `about`, `faqs`, `policies`.
- **Owner Draft Preview** (`app/preview/store/[slug]/page.tsx`): server-side BFF calls `GET /dropshipper/store/preview` and `GET /dropshipper/store/preview/products`, rendering the same 3 templates with an owner banner.

---

## 2. Root-Cause Analysis (With Evidence)

### 2.1 Product Images Showing as Grey Boxes on Partner Storefronts
1. **Empty `bg-slate-100` boxes with `null` fallback and zero `onError` handling**:
   - `app/s/[slug]/_components/templates/modern-tech.tsx:83,90-101`
   - `app/s/[slug]/_components/templates/flash-deal.tsx:76,88-99`
   - `app/s/[slug]/_components/templates/minimal-boutique.tsx:65,69-80`
   - `app/s/[slug]/products/[productSlug]/_components/store-product-detail.tsx:124-132`
   - `app/s/[slug]/_components/store-cart-context.tsx:217,223-232`
   - Every card renders `{img ? <img src={img} ... /> : null}` inside `bg-slate-100`. When `img` is empty OR fails to load (404, broken external URL, hotlink/CORS block), the user sees a blank grey box. By contrast, main-site `app/(client)/products/_components/product-card.tsx:98-119` uses `<Image fill />` + `onError` + icon placeholder.
2. **Cards ignore `product.media` when `product.image_src` is empty**:
   - Backend `_to_public_product` (`app/services/dropshipper_store_service.py:1204`) returns `image_src=product.image_src` even when `image_src == ""` and `content.gallery` has images. External products with empty `image_urls` also serialize `image_src=""` (`L1337,1452`).
   - All 3 frontend templates only read `mediaUrl(product.image_src)` and never fall back to `product.media.find(m => m.kind === "image")?.url`.
3. **`mediaUrl()` silently drops relative paths lacking a leading `/` and defaults to `127.0.0.1:8001`**:
   - `lib/mart-api/media-url.ts:2-18`: paths like `media/products/foo.jpg` fail `new URL(value)` and return `""` → grey box. Non-prod/misconfigured builds default `API_BASE_URL` to `http://127.0.0.1:8001`.
4. **Raw `<img>` with no lazy loading or optimizer**:
   - Storefront cards bypass `next/image` / Cloudflare image optimization (`vite.config.ts:26`) and hit `${API_BASE_URL}/media/...` (which `307`-redirects to R2) with no `loading="lazy"`, `decoding="async"`, or error boundary.

### 2.2 ~10-Second Load Time of the Dropshipper Portal
1. **742 KB (9,170-line) synchronous client-side i18n dictionary**:
   - `app/dropshipper/layout.tsx:20` mounts `"use client"` `I18nProvider` → `lib/i18n/translate.ts:2-3` statically imports all 9,170 lines of `lib/i18n/phrases.ts` (both `bn` and `en` for the entire app) plus `messages.ts` (26 KB) into the client bundle.
2. **Blocking SSR metadata fetch on root layout**:
   - `app/layout.tsx:38-40` runs `await connection(); await getPublicSiteSettings();` with `htmlLimitedBots: /.*/` (`next.config.ts:50`), blocking initial HTML streaming on every route including `/dropshipper`.
3. **4-stage sequential client waterfall + duplicate `getDropshipperMe()`**:
   - Stage 0: `app/dropshipper/layout.tsx` does zero server-side auth/data prefetch.
   - Stage 1: `CustomerAuthProvider` (`customer-auth-provider.tsx:112-140`) fetches `getCustomerSession()` (+ optional cart merge) while `DropshipperShell` (`dropshipper-shell.tsx:142-151`) blocks the full screen with `"Loading Partner Portal..."`.
   - Stage 2: `CustomerAuthProvider` (`L97-110`) AND `DropshipperShell` (`L93`) **both** call `getDropshipperMe()` (duplicate round-trip).
   - Stage 3: Only after `getDropshipperMe()` resolves does `DropshipperShell` (`L111-115`) call `Promise.allSettled([getMySubscription(), getMyStore(), getPartnerAnalyticsOverview()])`, keeping `{children}` unmounted until all 3 settle.
   - Stage 4: Only after Stage 3 finishes do `DropshipperOverviewPage` (`app/dropshipper/page.tsx:31-54`) and `OnboardingChecklistCard` (`L31-45`) mount and fire `getDropshipperWallet()`, `listDropshipOrders()`, and `getOnboardingChecklist()`.
4. **Full blocking waterfall re-runs on EVERY sidebar navigation**:
   - `app/dropshipper/_components/dropshipper-shell.tsx:136` includes `pathname` in its `useEffect` dependency array, resetting `loading = true` (`L91`) and re-fetching all 4 shell APIs on every route transition.
5. **Unpreloaded 451 KB icon font**: `app/fonts/material-symbols-outlined.woff2` (`preload: false` in `app/layout.tsx:33`).

### 2.3 Material Icon Names Flashing as Raw Text (FOUT)
- `app/layout.tsx:27-34` loads `material-symbols-outlined.woff2` (451 KB) with `display: "swap"` and `preload: false`.
- `app/globals.css:280-295,307-315` sets `font-family: var(--font-material-symbols), sans-serif` with `::before { content: attr(data-icon); }` and **no fixed `width: 1em; height: 1em; overflow: hidden` box**.
- Result: while the 451 KB font downloads, browsers render literal ligature names (`storefront`, `account_balance_wallet`, etc.) in `sans-serif`, causing layout shift and visible raw text flash.

### 2.4 Hardcoded Fake Reviews & Hardcoded Storefront Copy
- **Hardcoded fake reviews** (`app/s/[slug]/_components/templates/shared.tsx:87-106`):
  - `Tanvir Ahmed` (Dhaka, 5★), `Nusrat Jahan` (Chattogram, 5★), `Rafiqul Islam` (Sylhet, 5★).
  - Rendered verbatim in `modern-tech.tsx:413-440`, `minimal-boutique.tsx:326-354`, and `flash-deal.tsx:370-398` (where `flash-deal.tsx:374` misleadingly titles them *"Verified Buyer Reviews"*).
- **Hardcoded non-editable trust badges** (`shared.tsx:80-85`): *"Cash on Delivery"*, *"Fast Delivery"*, *"Quality Checked"*, *"Easy Support"*.
- **Hardcoded English template/page fallbacks**: hero/promo copy in `modern-tech.tsx:209-226,395-406`, `minimal-boutique.tsx:146-162,214-319`, `flash-deal.tsx:113-363`; footer & info page defaults in `store-chrome.tsx:203,214,353`, `about/page.tsx:40`, `faqs/page.tsx:57-83`, `policies/page.tsx:38,41`, `store-product-detail.tsx:311-323`.

---

## 3. Duplicated / Overlapping Dashboard Settings

Under `app/dropshipper/_config/nav.ts:43-112`, "More Tools" exposes 4 separate storefront pages alongside the 6-tab Studio (`/dropshipper/storefront`), `Shop Settings` (`/dropshipper/settings`), and `My Store Products` (`/dropshipper/products`):

| Setting Group | Editor A | Editor B | Stored API & Field(s) | Read on `/s/[slug]` | Conflict / Gap |
| --- | --- | --- | --- | --- | --- |
| **Homepage Sections** | `/dropshipper/storefront` → `Homepage Sections` tab (`brand-sections-tabs.tsx:330-431`) | `/dropshipper/storefront/sections` (`sections/page.tsx:111-161`) | `PATCH /dropshipper/store` → `sections_config` | `orderedEnabledSections()` in all 3 templates | Standalone `/sections` edits only `enabled`/`order` (no `title`/`subtitle`); Studio tab edits `title`/`subtitle` too but omits `pages_config`. |
| **SEO & Tracking** | `/dropshipper/storefront` → `SEO & Tracking` tab (`products-seo-tabs.tsx:480-738`) | `/dropshipper/storefront/seo` (`seo/page.tsx:14-273`) | `PATCH /dropshipper/store/seo-tracking` → `seo_*`, `*_verification`, pixel/CAPI/GTM/GA4/TikTok | `layout.tsx:65-92,159-164`, `store-tracking.tsx` | Studio tab has OG image upload + regex validation but lacks UI CAPI/GTM plan lock; standalone `/seo` has plan lock but lacks OG image upload + regex validation. |
| **Brand Identity** | `/dropshipper/storefront` → `Brand & Hero` tab (`brand-sections-tabs.tsx:68-223`) | `/dropshipper/settings` (`settings/page.tsx:110-180`) | **A**: `PATCH /dropshipper/store` → `brand_config.*`<br>**B**: `PATCH /dropshipper/profile` → `DropshipperProfile.shop_*` | `/s/[slug]` reads **only** `store.brand_config`; portal sidebar reads `profile.shop*` | Split source of truth — editing Shop Name/Logo/Phone in Settings does not update `/s/[slug]`. `brand_config.email`, `address`, `youtube_url` are rendered in `StoreFooter` but have no editor inputs. |
| **Store Products** | `/dropshipper/storefront` → `My Store Products` tab (`products-seo-tabs.tsx:1-479`) | `/dropshipper/products` (`products/page.tsx:1-355`) | `/dropshipper/store/products` (+ `/dropshipper/external-products` on `/products`) | `GET /public/stores/{slug}/products` | Studio tab only manages Implesia imports; `/dropshipper/products` manages both Implesia + external products. |
| **Navbar & Footer** | `/dropshipper/storefront/navigation` (`navigation/page.tsx:1-318`) | Conceptual overlap with `Brand & Hero` & `Pages` | `PATCH /dropshipper/store` → `navbar_config`, `footer_config` | `store-chrome.tsx:49-70,160,190-251,363` | `navbar_config.show_search` is a **dead toggle** (never read in `StoreHeader`). `footer_config.about_text` overlaps with `brand_config.tagline` and `pages_config.about`. |
| **Templates & Theme** | `/dropshipper/storefront` → `Templates` & `Theme` tabs (`templates-theme-tabs.tsx`) | Single editor | `PATCH /dropshipper/store` → `template_id`, `theme_config` | `layout.tsx:154`, `page.tsx:36-44` | `TemplatesTab` redundantly re-fetches `getMySubscription()` already loaded by `DropshipperShell`. |
| **Info / Policy Pages** | `/dropshipper/storefront/sections` (`sections/page.tsx:164-185`) | Not in Studio | `PATCH /dropshipper/store` → `pages_config` | `about/page.tsx`, `faqs/page.tsx`, `policies/page.tsx` | Isolated from Studio; keys (`about`, `faq`, `return_policy`, `privacy_policy`) must be preserved as real pages in Phase 6/12. |

---

## 4. Existing Store Data Shapes to Preserve in Phase 6 Migration / Backfill

The Phase 6 (`feat/mp06-engine`) additive migration and idempotent backfill script (dry-run by default) MUST preserve 100% of these existing anonymised store shapes without altering or dropping legacy columns:

1. **Published & unpublished stores**: `is_published=True` (with `published_at`) → create immutable Version 1 (`status='published'`) and set `published_version_id`; `is_published=False` → create draft Version 1 (`status='draft'`) and set `draft_version_id` while leaving `published_version_id=NULL`.
2. **Legacy `template_id` values**: `'modern_tech'`, `'minimal_boutique'`, `'flash_deal'` (keep existing DB `CHECK` constraint untouched; store new template key on version rows).
3. **Null optional JSON columns**: older stores have `navbar_config = NULL`, `footer_config = NULL`, `pages_config = NULL`; backfill must apply sensible defaults without failing.
4. **Populated legacy JSON shapes**:
   - `theme_config`: `{ primary_color, secondary_color, accent_color, button_color, button_text_color, header_bg, background_color }`
   - `brand_config`: `{ shop_name, tagline, logo_url, favicon_url, phone, whatsapp, email, address, facebook_url, instagram_url, youtube_url, announcement_text, announcement_enabled }`
   - `hero_config`: `{ title, subtitle, cta_text, cta_href, banner_image_url, mobile_banner_url }`
   - `sections_config`: list of `{ id, type, enabled, title, subtitle, order }` where `type ∈ { hero, trust_badges, featured_products, categories, all_products, promo_banner, reviews }`
   - `navbar_config`: `{ links?: [{ label, href }], show_search?, show_cart?, sticky? }`
   - `footer_config`: `{ about_text?, quick_links?: [{ label, href }], show_social?, show_whatsapp?, copyright_text? }`
   - `pages_config`: `{ about?, faq?, return_policy?, privacy_policy? }`
5. **Historical slug redirects**: `dropshipper_store_slug_redirects` rows must continue returning `301` with `X-Store-Redirect-Slug` on `/s/<old-slug>` and `/s/<old-slug>/products/<product-slug>`.
6. **Hybrid catalogs**: stores containing `DropshipperStoreProduct` (Implesia catalog) and/or `DropshipperExternalProduct` (partner self-fulfilled) with empty or populated `image_urls`.
7. **SEO & Tracking columns**: all 11 SEO/pixel/CAPI/GTM/GA4/TikTok columns on `dropshipper_stores` remain authoritative and readable without re-entry.

---

## 5. Prioritised Fix List (Mapped to Upcoming Phases)

| Priority | Issue | Target Phase | Action |
| --- | --- | --- | --- |
| **P0** | Hardcoded fake reviews (`Tanvir` / `Nusrat` / `Rafiqul`) labeled *"Verified Buyer Reviews"* | Phase 7 (Template P2) | Remove `STORE_REVIEWS`; render only real approved product reviews for the store's products, auto-hiding the section when empty. |
| **P0** | Product images rendering as grey boxes on `/s/[slug]` | Phase 7 (Template P2) | Backend: fall back `image_src` to first gallery/media image. Frontend: normalize `mediaUrl()` for relative paths, fall back to `product.media`, add `onError` + clean placeholder icon, `loading="lazy"` / `decoding="async"`, and proper aspect-ratio sizing. |
| **P0** | Material icon text flash (FOUT) | Phase 7 / 15 (quick CSS/font fix) | Set fixed `1em × 1em; overflow: hidden` box on `.material-symbols-outlined`, switch font `display: "block"` (or `optional`), enable `preload: true` or subset the 451 KB icon font to used glyphs. |
| **P1** | ~10s Dropshipper Portal load & route-change spinner | Phase 11 / 15 (Portal perf) | Remove `pathname` from `DropshipperShell`'s `useEffect` deps; eliminate duplicate `getDropshipperMe()`; parallelize shell + page fetches (or SSR-prefetch in layout); split `lib/i18n/phrases.ts` (742 KB) by active locale / route chunk instead of statically bundling both languages. |
| **P1** | Untyped `navbar_config`/`footer_config`/`pages_config` & split Brand/Settings editors | Phase 6 & 11 (Template P1 & P4) | Introduce versioned `store_versions` + `store_pages` + typed section schema registry with strict backend validation & HTML sanitization; consolidate the 4 fragmented "More Tools" storefront pages + Studio into one unified **Online Store** editor with draft/publish & single source of truth for brand fields. |
| **P2** | Dead `navbar_config.show_search` toggle & uneditable footer contact fields | Phase 12 (Template P5) | Wire search toggle in `StoreHeader` (or remove dead field) and expose `email`, `address`, `youtube_url` in the unified Storefront editor. |
