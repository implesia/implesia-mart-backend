# Scaling & Database Connection Budget (`implesia-mart-backend`)

This document captures the connection pool budget, statement-timeout safeguards, and PgBouncer recommendation for scaling Implesia Mart to 10,000+ partner storefronts. **No infrastructure changes are applied automatically** — worker counts, Postgres `max_connections`, and PgBouncer deployment are infrastructure decisions made by the platform owner.

---

## 1. Connection Pool Formula

Every Uvicorn / Gunicorn worker process creates its own SQLAlchemy async pool (`app/db/session.py`):

```text
total_api_connections = workers × (db_pool_size + db_max_overflow)
```

To prevent `FATAL: sorry, too many clients already` errors during traffic spikes, keep:

```text
workers × (db_pool_size + db_max_overflow) + background_jobs_reserve < Postgres max_connections − admin_reserve
```

Where:
- `admin_reserve`: at least `10` connections (Postgres `superuser_reserved_connections` + migrations + ad-hoc ops/backups).
- `background_jobs_reserve`: `5–10` connections for scheduled jobs and health probes.

### Current Code Defaults (`app/core/config.py`)

| Setting | Default | Notes |
| --- | --- | --- |
| `DB_POOL_SIZE` | `10` | Steady-state connections per worker |
| `DB_MAX_OVERFLOW` | `10` | Burst connections per worker |
| `DB_POOL_TIMEOUT` | `15` s | Fail-fast wait when pool is exhausted |
| `DB_POOL_RECYCLE` | `1800` s | Recycle idle connections every 30 min |
| `pool_pre_ping` | `True` | Enabled in `app/db/session.py` for PostgreSQL |
| `PUBLIC_STOREFRONT_STATEMENT_TIMEOUT_MS` | `5000` ms | Applied via `SET LOCAL statement_timeout` on public storefront read sessions (`PublicDbSession`) |
| `STORE_PLAN_FEATURES_CACHE_TTL_SECONDS` | `60` s | Redis cache for read-only storefront plan features (`store_plan_features:{store_id}`) |

### Example Connection Budgets (with default `10 + 10 = 20` per worker)

| API Workers | Max API Connections | Recommended Postgres `max_connections` (direct, no PgBouncer) |
| --- | --- | --- |
| 2 | 40 | ≥ 100 |
| 4 | 80 | ≥ 120 |
| 6 | 120 | ≥ 160 |
| 8 | 160 | ≥ 200 (or put PgBouncer in front) |

If your Postgres instance has `max_connections = 100` (common default on managed Postgres) and you run 4 workers without PgBouncer, lower `DB_POOL_SIZE=8` and `DB_MAX_OVERFLOW=7` (`4 × 15 = 60 < 100 − 20`).

---

## 2. Public Storefront Safeguards (Phase 4)

1. **Zero-write public reads (A-11):** Public storefront GETs use `resolve_effective_plan_readonly` + Redis cache (`store_plan_features:{store_id}`, 60 s TTL). Shopper page views never trigger `INSERT`/`UPDATE`, `commit()`, or wallet auto-renew. The plan-features cache is consulted only after the publish gate (`is_published` and approved partner). It is not a cache of the store JSON.
2. **Visibility JSON is `private, no-store`:** `GET /api/v1/public/stores/{slug}`, `/routing`, `/products`, `/products/{product_slug}`, and `/lp/{product_slug}` must not be stored by a shared cache. The scale layer for `/s/{slug}` is the frontend HTML edge cache (`revalidate` + `store:<slug>` purge). Caching the JSON that SSR re-reads after that purge re-publishes a draft storefront.
3. **Per-statement timeout (B-08):** Public read endpoints in `app/api/v1/endpoints/public_stores.py` use `PublicDbSession`, which runs `SET LOCAL statement_timeout = '5000ms'` on PostgreSQL so a slow query cannot pin a pool connection indefinitely.
4. **Batch-safe background jobs (A-12):** `run_premium_grace_sweep` and `run_plan_expiry_reminders_job` filter to candidate rows only and iterate via keyset pagination (`batch_size=500`) with a commit per batch.
5. **Composite hot-path indexes (B-09, migration `0151`):**
   - `orders(dropshipper_id, created_at DESC)`
   - `orders(dropshipper_id, origin, created_at)`
   - `dropshipper_incomplete_orders(store_id, phone)`

---

## 3. PgBouncer Recommendation (Decision Needed Before Enabling)

When scaling past **4+ API workers** or **high concurrent storefront traffic**, place **PgBouncer** in front of PostgreSQL in **transaction pooling** mode (`pool_mode = transaction`):

- **PgBouncer settings:** `default_pool_size = 40`, `max_client_conn = 500`, `reserve_pool_size = 10`.
- **SQLAlchemy / asyncpg requirement:** When connecting through PgBouncer in transaction pooling mode, disable prepared statement caching (`statement_cache_size=0` on asyncpg connect args) so pooled connections do not collide on prepared statement names.
- **Note on `SET LOCAL`:** `SET LOCAL statement_timeout`, `SET LOCAL lock_timeout`, and `SET LOCAL idle_in_transaction_session_timeout` are transaction-scoped and safe with PgBouncer transaction pooling.
- **Note on Advisory Locks / Migrations:** Run `alembic upgrade head` against the **direct** PostgreSQL connection (bypassing PgBouncer transaction pooling), because `CREATE INDEX CONCURRENTLY` and session-level advisory locks require a direct session.

---

## 4. Public Session Timeouts (D2) & Redis Fallback (C4)

- **Public read session timeouts (`PublicDbSession`, PostgreSQL only, skipped on SQLite):**
  - `PUBLIC_STOREFRONT_STATEMENT_TIMEOUT_MS` (default `5000` ms)
  - `PUBLIC_STOREFRONT_LOCK_TIMEOUT_MS` (default `5000` ms)
  - `PUBLIC_STOREFRONT_IDLE_IN_TX_TIMEOUT_MS` (default `60000` ms)
  - All three use `SET LOCAL` (never plain `SET`) so they never leak across pooled connections.
- **Redis fallback (C4):** When Redis is unavailable, `redis_client` falls back to per-process in-memory storage. In that degraded mode, after-commit `store_plan_features:{store_id}` invalidations reach only the current worker process and the 60 s TTL bounds cross-worker staleness.

---

## 5. Production / Staging Deploy Reminders

1. **`scripts/start.sh` vs Migration `0151`:** `scripts/start.sh` runs `alembic upgrade head` on every container boot using `DATABASE_URL`. A `CREATE INDEX CONCURRENTLY` build on a large table can exceed the Dockerfile healthcheck (`start-period 20s`).
   - **Required order:** Take a verified DB backup first → run `alembic upgrade head` (migration `0151`, and `0150` if not yet applied) as a **separate one-off command** over a **direct PostgreSQL connection** (not PgBouncer transaction pooling) **before** booting the new image. `0151` sets `SET statement_timeout = 0` and `SET lock_timeout = '10s'` on its autocommit connection; if `lock_timeout` hits, it fails cleanly and can be rerun safely.
2. **Turnstile pairing:** Set `NEXT_PUBLIC_TURNSTILE_SITE_KEY` (frontend) and `TURNSTILE_SECRET_KEY` (backend) **together**, or leave **both** unset.
3. **New environment variables / secrets to configure (names only):**
   - Frontend Wrangler secret (prod & staging): `REVALIDATE_SECRET`
   - Backend `.env.production` / staging: `FRONTEND_REVALIDATE_URL` (e.g. `https://mart.implesia.com/api/internal/revalidate`), `FRONTEND_REVALIDATE_SECRET` (same value as `REVALIDATE_SECRET`), optional `EDGE_REVALIDATE_FLUSH_SECONDS` (default `30`).
   - Workers Cache purges execute inside the Worker via `revalidateTag`; no Cloudflare API token or Zone ID is required.

