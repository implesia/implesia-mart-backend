# QA Fix Phase 0 — Baseline Report (`implesia-mart-backend`)

Recorded on `2026-12-07` from branch `fix/qa-phase-0-baseline` (branched off `testing`). No code, config, dependency, lockfile, or migration changes were made.

## 1. Git Baseline

- `testing` HEAD: `f161f9c` (`Merge pull request #38 from implesia/cursor/fix-storefront-migration-and-password-script-63b6`)
- Matches audited baseline (`f161f9c`): **YES** (0 commits since audited baseline).

## 2. Project Rules Summary (10 Bullets)

1. Read `AGENTS.md`, `docs/AI_INSTRUCTIONS.md`, `docs/PLANNING_POINTER.md`, and `docs/` before changing code; check frontend `docs/ops/RELEASE_LOG.md` for live production state.
2. Never commit to, merge into, rebase onto, or PR against `main`; land feature branches (`fix/qa-phase-<N>-<short-name>`) via PR into `testing` only.
3. Never deploy, run migrations against staging/production, force-push, or rewrite pushed history.
4. Zero data loss: all DB migrations must be additive and backward-compatible with working `downgrade()`; backfills must be idempotent and non-destructive; never delete live rows.
5. Never commit, print, log, or change secrets/tokens/PII or `.env` files; document env var names only and use fake test data.
6. Keep business rules in `app/services/`, not route handlers; keep API responses backward-compatible.
7. Write a failing test reproducing each finding first, then apply the minimal fix and commit both together (`<FINDING-ID>: <short message>`).
8. After every task, update `docs/CHANGELOG.md` (newest first) and update `docs/BUSINESS_LOGIC.md`, `docs/API.md`, and `docs/TODO.md` when applicable.
9. Run full checks (`ruff check`, `ruff format --check`, `mypy app`, `pytest`) before committing; never add `skip`, `xfail`, or `# type: ignore` to silence failures.
10. Stop and escalate under `DECISION NEEDED` whenever a fix requires a product/business/pricing policy decision.

## 3. Baseline Check Results

Installed dev extras via `uv sync --extra dev --frozen` (no lockfile change).

| Check | Result | Details |
| :--- | :--- | :--- |
| `uv run ruff check .` | **PASS** (exit 0) | `All checks passed!` |
| `uv run ruff format --check .` | **FAIL** (exit 1, pre-existing baseline drift) | `84 files would be reformatted, 814 files already formatted` |
| `uv run mypy app` | **PASS** (exit 0) | `Success: no issues found in 510 source files` |
| Unit tests (`tests/test_*.py`, 175 files, 8 shards) | **PASS** (exit 0) | **1,091 passed**, 0 failed, 0 skipped (shard durations: 244s–410s) |
| Postgres integration tests (`tests/integration`, 25 files) | **PASS** (exit 0) | **41 passed**, 0 failed, 2 warnings in `341.27s` (local throwaway Docker Postgres 16) |
| **Combined `pytest` total** | **PASS** | **1,132 passed, 0 failed, 0 skipped** |

Notes:
- Running `uv run pytest -q` without local Postgres skips the 41 tests under `tests/integration/`; running with local Docker Postgres (`POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5434`) executed and passed all 41.
- Pre-existing warnings: `SADeprecationWarning` on `noload` (`app/services/cart_service.py:36`), `StarletteDeprecationWarning` (`tests/test_mp00_baseline_fixes.py:24`, `tests/test_realtime_ws.py:9`), and `PytestWarning` (`tests/test_p2_email_password_reset.py:88`).

## 4. Alembic Sanity (Local Throwaway Postgres 16)

- `uv run alembic heads` → single head: **`0147 (head)`** (`alembic/versions/0147_store_version_created_by_index.py`).
- Throwaway local DB `implesia_mart_alembic_p0` on `127.0.0.1:5434`:
  - `alembic upgrade head` → **`0147 (head)`** (PASS)
  - `alembic downgrade -1` → **`0146`** (PASS)
  - `alembic upgrade head` → **`0147 (head)`** (PASS)
- Throwaway DB dropped and Docker Postgres container torn down (`docker compose down -v`).

## 5. Evidence Paths Verified (14/14 Present)

- `app/services/dropship_subscription_service.py` — OK
- `app/services/dropship_wallet_service.py` — OK
- `app/services/scheduler_service.py` — OK (`JOB_REGISTRY` at line 114)
- `app/services/storefront_grace_service.py` — OK
- `app/services/storefront_domain_service.py` — OK
- `app/services/dropshipper_hybrid_service.py` — OK
- `app/services/dropshipper_store_service.py` — OK
- `app/services/dropship_order_service.py` — OK
- `app/services/dropshipping_service.py` — OK
- `app/rate_limit.py` — OK
- `app/core/config.py` — OK
- `app/db/session.py` — OK
- `app/api/v1/endpoints/public_stores.py` — OK
- `app/api/v1/endpoints/dropshipper_storefront_engine.py` — OK

## 6. Reusable Test Helpers & Fixtures

- **Core fixtures (`tests/conftest.py`)**: `db_session` (in-memory SQLite + `StaticPool` + `ensure_system_roles` + `redis_client.reset_memory_state()`), `client` (`AsyncClient` with `get_db` override), `superadmin_token`, `auth_headers`.
- **Postgres integration fixtures (`tests/integration/conftest.py`, `tests/integration/postgres.py`, `tests/integration/helpers.py`)**: throwaway `implesia_mart_integration` DB create/drop helpers.
- **Dropshipper / Store / Plan / Wallet helpers**:
  - `tests/test_dropshipping_wallet_orders.py`: `_create_approved_dropshipper`, `_create_dropship_product`
  - `tests/test_dropshipper_storefronts.py`: `_create_approved_dropshipper`, `_create_dropship_product`
  - `tests/test_dropshipping_plans.py`: `_make_partner`
  - `tests/test_p4a_plans_history.py`: `_seed_admin_and_partner`
  - `tests/test_p3b_scheduler_expiry.py`: `_seed_partner_and_admin`
  - `tests/test_mp02_wallet_payouts.py`: `_seed_partner_and_admin`
  - `tests/test_mp06_storefront_engine.py` & `tests/test_dropship_order_routing.py`: `_seed_partner_and_store`
  - `tests/test_mp13_premium_gating.py` & `tests/test_mp14_custom_domain.py`: `_seed_partner_with_plan`
