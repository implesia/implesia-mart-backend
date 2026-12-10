"""After-commit cache invalidation & batched Cloudflare Workers Cache tag revalidation (B3, C1–C4).

Design:
- Writers call `mark_store_changed(...)`, `mark_plan_changed(...)`, or
  `mark_all_stores_plan_changed(...)` inside the active DB transaction. These ONLY record
  pending items in `db.sync_session.info`.
- A SQLAlchemy `after_commit` listener fires ONLY after the transaction commits (never before,
  never on rollback). It schedules an async task (retained in `_BACKGROUND_TASKS` so it is never
  garbage-collected) that:
  1. Deletes `store_plan_features:{store_id}` (or all `store_plan_features:*`) from Redis.
  2. Enqueues edge tags (`store:<slug>`, `product:<slug>:<product_slug>`) into the Redis set
     `edge:revalidate:pending`.
- A background flusher runs every `EDGE_REVALIDATE_FLUSH_SECONDS` (default 30s) in a single worker
  under a Redis distributed lock (`SET NX EX`), pops up to 100 tags per request, signs them with
  HMAC-SHA256 (`FRONTEND_REVALIDATE_SECRET`), and POSTs to `FRONTEND_REVALIDATE_URL`.
  On failure it retries with backoff and leaves tags in `edge:revalidate:pending`.

Redis fallback note (C4):
  When Redis is unavailable, `redis_client` falls back to per-process in-memory storage.
  In that degraded mode, invalidations reach only the current worker process and the 60s
  `store_plan_features` TTL bounds cross-worker staleness.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.services.redis_client import redis_client

logger = get_logger("storefront_revalidation")

PENDING_EDGE_TAGS_KEY = "edge:revalidate:pending"
DEAD_LETTER_EDGE_TAGS_KEY = "edge:revalidate:dead_letter"
RETRY_AFTER_UNTIL_KEY = "edge:revalidate:retry_after_until"
FLUSH_LOCK_NAME = "edge_revalidate_flush"
MAX_TAGS_PER_REQUEST = 100
MAX_EDGE_TAG_LENGTH = 200
DEAD_LETTER_TTL_SECONDS = 7 * 24 * 3600  # 7 days (G2)
DEAD_LETTER_MAX_MEMBERS = 10_000  # oldest-first trim cap (G2)
DEAD_LETTER_HTTP_STATUSES = frozenset({400, 413, 422})  # permanent bad-request only (G1)
MAX_RETRY_AFTER_SECONDS = 120  # cap Retry-After on 429 (G1)
_INFO_KEY = "_storefront_invalidation_pending"
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()
_HOOKS_REGISTERED = False


def _short_sha1(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def build_store_tag(store_slug: str) -> str:
    """Build a <=200-code-point store edge tag matching frontend `buildStoreEdgeTag` (F1/G4).

    Slugs are expected to be ASCII/BMP (no emoji); length is compared by Unicode code points
    (`len(s)` in Python == `[...s].length` in JS) so non-BMP characters still produce identical
    outputs on both sides.
    """
    clean = (store_slug or "").strip().lower()
    if not clean:
        return ""
    raw = f"store:{clean}"
    if len(raw) <= MAX_EDGE_TAG_LENGTH:
        return raw
    return f"store:h:{_short_sha1(clean)}"


def build_product_tag(store_slug: str, product_slug: str) -> str:
    """Build a <=200-code-point product edge tag matching frontend `buildProductEdgeTag` (F1/G4).

    Shared rule (backend + frontend):
    - Slugs are expected to be ASCII/BMP; length is measured in Unicode code points on both sides.
    - If `product:<store>:<product>` is <=200 code points, emit it verbatim.
    - Otherwise hash the product slug with SHA-1[:16]: `product:<store>:h:<sha1[:16]>`
      (also hashing `<store>` if it exceeds 80 code points).
    """
    clean_store = (store_slug or "").strip().lower()
    clean_product = (product_slug or "").strip()
    if not clean_store or not clean_product:
        return ""
    raw = f"product:{clean_store}:{clean_product}"
    if len(raw) <= MAX_EDGE_TAG_LENGTH:
        return raw
    store_part = clean_store if len(clean_store) <= 80 else f"h:{_short_sha1(clean_store)}"
    return f"product:{store_part}:h:{_short_sha1(clean_product)}"


@dataclass
class _PendingInvalidation:
    plan_store_ids: set[uuid.UUID] = field(default_factory=set)
    plan_dropshipper_ids: set[uuid.UUID] = field(default_factory=set)
    invalidate_all_plans: bool = False
    store_ids_for_tags: set[uuid.UUID] = field(default_factory=set)
    dropshipper_ids_for_tags: set[uuid.UUID] = field(default_factory=set)
    tags: set[str] = field(default_factory=set)
    revalidate_all_stores: bool = False
    async_engine: Any = None


def _get_pending(db: AsyncSession) -> _PendingInvalidation:
    ensure_session_hooks()
    info = db.sync_session.info
    pending = info.get(_INFO_KEY)
    if not isinstance(pending, _PendingInvalidation):
        pending = _PendingInvalidation()
        info[_INFO_KEY] = pending
    if pending.async_engine is None:
        bind = getattr(db, "bind", None)
        if bind is not None:
            raw = getattr(bind, "engine", bind)
            from sqlalchemy.ext.asyncio import AsyncEngine

            pending.async_engine = raw if isinstance(raw, AsyncEngine) else AsyncEngine(raw)
    return pending


def mark_store_changed(
    db: AsyncSession,
    *,
    store_id: uuid.UUID | None = None,
    dropshipper_id: uuid.UUID | None = None,
    slug: str | None = None,
    product_slugs: Iterable[str] = (),
    old_slugs: Iterable[str] = (),
    invalidate_plan_cache: bool = False,
) -> None:
    """Record storefront changes in `db.info` to invalidate/revalidate strictly after commit."""
    pending = _get_pending(db)
    clean_slug = (slug or "").strip().lower()
    if clean_slug:
        st = build_store_tag(clean_slug)
        if st:
            pending.tags.add(st)
        for pslug in product_slugs:
            pt = build_product_tag(clean_slug, pslug)
            if pt:
                pending.tags.add(pt)
    for old_s in old_slugs:
        ot = build_store_tag(old_s)
        if ot:
            pending.tags.add(ot)
    if store_id is not None:
        if not clean_slug:
            pending.store_ids_for_tags.add(store_id)
        if invalidate_plan_cache:
            pending.plan_store_ids.add(store_id)
    if dropshipper_id is not None:
        if not clean_slug and store_id is None:
            pending.dropshipper_ids_for_tags.add(dropshipper_id)
        if invalidate_plan_cache:
            pending.plan_dropshipper_ids.add(dropshipper_id)


def mark_plan_changed(
    db: AsyncSession,
    *,
    store_id: uuid.UUID | None = None,
    dropshipper_id: uuid.UUID | None = None,
    slug: str | None = None,
) -> None:
    """Record plan/hold/grace changes in `db.info` for after-commit Redis DEL + edge tag enqueue."""
    mark_store_changed(
        db,
        store_id=store_id,
        dropshipper_id=dropshipper_id,
        slug=slug,
        invalidate_plan_cache=True,
    )


def mark_all_stores_plan_changed(db: AsyncSession) -> None:
    """Record global plan/settings change to invalidate all `store_plan_features:*` after commit."""
    pending = _get_pending(db)
    pending.invalidate_all_plans = True
    pending.revalidate_all_stores = True


async def mark_stores_listing_master_product(
    db: AsyncSession,
    *,
    product_id: uuid.UUID,
    product_slug: str | None = None,
    batch_size: int = 500,
) -> int:
    """Tag every published store listing `product_id` in batches (after-commit) (B3)."""
    from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct

    step = max(1, int(batch_size))
    last_id: uuid.UUID | None = None
    tagged = 0
    while True:
        stmt = (
            select(DropshipperStore.id, DropshipperStore.slug)
            .join(DropshipperStoreProduct, DropshipperStoreProduct.store_id == DropshipperStore.id)
            .where(
                DropshipperStoreProduct.product_id == product_id,
                DropshipperStore.is_published.is_(True),
            )
            .order_by(DropshipperStore.id.asc())
            .limit(step)
        )
        if last_id is not None:
            stmt = stmt.where(DropshipperStore.id > last_id)
        rows = (await db.execute(stmt)).all()
        if not rows:
            break
        for sid, sslug in rows:
            last_id = sid
            mark_store_changed(
                db,
                store_id=sid,
                slug=str(sslug),
                product_slugs=(product_slug,) if product_slug else (),
            )
            tagged += 1
        if len(rows) < step:
            break
    return tagged


async def _resolve_and_apply_pending(pending: _PendingInvalidation) -> None:
    """Execute Redis plan-cache DELs and edge-tag SADD strictly after DB commit."""
    from app.db.session import SessionLocal
    from app.models.dropshipper_store import DropshipperStore

    try:
        store_ids_to_del = set(pending.plan_store_ids)
        tags = set(pending.tags)

        need_lookup = bool(
            pending.plan_dropshipper_ids
            or pending.store_ids_for_tags
            or pending.dropshipper_ids_for_tags
            or pending.revalidate_all_stores
        )
        if need_lookup:
            try:
                session_ctx = (
                    AsyncSession(bind=pending.async_engine, expire_on_commit=False)
                    if pending.async_engine is not None
                    else SessionLocal()
                )
                async with session_ctx as ro_db:
                    if pending.revalidate_all_stores:
                        last_id: uuid.UUID | None = None
                        while True:
                            stmt = (
                                select(DropshipperStore.id, DropshipperStore.slug)
                                .where(DropshipperStore.is_published.is_(True))
                                .order_by(DropshipperStore.id.asc())
                                .limit(500)
                            )
                            if last_id is not None:
                                stmt = stmt.where(DropshipperStore.id > last_id)
                            rows = (await ro_db.execute(stmt)).all()
                            if not rows:
                                break
                            for sid, sslug in rows:
                                last_id = sid
                                if sslug:
                                    st = build_store_tag(str(sslug))
                                    if st:
                                        tags.add(st)
                            if len(rows) < 500:
                                break
                    else:
                        if pending.plan_dropshipper_ids or pending.dropshipper_ids_for_tags:
                            uids = pending.plan_dropshipper_ids | pending.dropshipper_ids_for_tags
                            uid_rows = (
                                await ro_db.execute(
                                    select(
                                        DropshipperStore.id,
                                        DropshipperStore.dropshipper_id,
                                        DropshipperStore.slug,
                                    ).where(DropshipperStore.dropshipper_id.in_(uids))
                                )
                            ).all()
                            for sid, uid, sslug in uid_rows:
                                if uid in pending.plan_dropshipper_ids:
                                    store_ids_to_del.add(sid)
                                if uid in pending.dropshipper_ids_for_tags and sslug:
                                    st = build_store_tag(str(sslug))
                                    if st:
                                        tags.add(st)
                        if pending.store_ids_for_tags:
                            slug_rows = (
                                await ro_db.execute(
                                    select(DropshipperStore.slug).where(
                                        DropshipperStore.id.in_(pending.store_ids_for_tags)
                                    )
                                )
                            ).all()
                            for (sslug,) in slug_rows:
                                if sslug:
                                    st = build_store_tag(str(sslug))
                                    if st:
                                        tags.add(st)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "storefront_invalidation_lookup_failed", error_type=type(exc).__name__
                )

        if pending.invalidate_all_plans:
            await redis_client.delete_prefix("store_plan_features:")
        else:
            for sid in store_ids_to_del:
                await redis_client.delete_key(f"store_plan_features:{sid}")

        if tags:
            await redis_client.sadd_strings(PENDING_EDGE_TAGS_KEY, tags)
    except Exception as exc:  # noqa: BLE001
        logger.error("storefront_invalidation_apply_failed", error_type=type(exc).__name__)


def _schedule_pending(pending: _PendingInvalidation) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_resolve_and_apply_pending(pending))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


async def drain_pending_invalidation_tasks() -> None:
    """Await all scheduled after-commit invalidation tasks (primarily for deterministic tests)."""
    while _BACKGROUND_TASKS:
        tasks = list(_BACKGROUND_TASKS)
        await asyncio.gather(*tasks, return_exceptions=True)


def _on_after_commit(session: Session) -> None:
    pending = session.info.pop(_INFO_KEY, None)
    if isinstance(pending, _PendingInvalidation):
        _schedule_pending(pending)


def _on_after_rollback(session: Session) -> None:
    session.info.pop(_INFO_KEY, None)


def ensure_session_hooks() -> None:
    global _HOOKS_REGISTERED
    if _HOOKS_REGISTERED:
        return
    event.listen(Session, "after_commit", _on_after_commit)
    event.listen(Session, "after_rollback", _on_after_rollback)
    _HOOKS_REGISTERED = True


def sign_revalidate_payload(secret: str, timestamp: str, raw_body: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.{raw_body}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _parse_retry_after_seconds(header_value: str | None) -> int | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        secs = int(float(raw))
        return max(1, min(MAX_RETRY_AFTER_SECONDS, secs))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
        delta = int(dt.timestamp() - time.time())
        if delta > 0:
            return min(MAX_RETRY_AFTER_SECONDS, delta)
    except Exception:  # noqa: BLE001
        return None
    return None


async def flush_pending_edge_revalidations(
    *,
    http_client: httpx.AsyncClient | None = None,
    max_retries: int = 1,
    max_tags_per_cycle: int | None = None,
    request_timeout: float | None = None,
    dead_letter_max_members: int = DEAD_LETTER_MAX_MEMBERS,
    dead_letter_ttl_seconds: int = DEAD_LETTER_TTL_SECONDS,
) -> dict[str, int]:
    """Single-worker Redis-locked flusher sending at most N signed tags per cycle (S2/G1/G2).

    - Caps tags per cycle at `min(100, EDGE_REVALIDATE_MAX_TAGS_PER_CYCLE)` (F3).
    - Dead-letters ONLY permanent bad-request statuses `{400, 413, 422}` into a bounded
      timestamp-scored sorted set (`DEAD_LETTER_EDGE_TAGS_KEY`, 7d TTL, max 10,000) (G1/G2).
    - Treats `401`, `403`, `404`, `408`, `429`, other 4xx, 5xx, and timeouts as retryable:
      keeps tags pending with backoff, logs actionable ERROR messages, and honours
      `Retry-After` on `429` (capped at 120s) (G1).
    """
    url = settings.frontend_revalidate_url.strip()
    secret = settings.frontend_revalidate_secret.get_secret_value().strip()
    if not url or not secret:
        logger.debug("edge_revalidate_skipped_unconfigured")
        return {"configured": 0, "sent": 0, "batches": 0, "failed": 0, "remaining": 0}

    # G1: Respect active Retry-After window from a prior 429 response
    retry_state = await redis_client.get_json(RETRY_AFTER_UNTIL_KEY)
    if isinstance(retry_state, dict):
        until_ts = retry_state.get("until")
        if isinstance(until_ts, (int, float)) and until_ts > time.time():
            return {
                "configured": 1,
                "rate_limited": 1,
                "sent": 0,
                "batches": 0,
                "failed": 0,
                "dead_lettered": 0,
                "remaining": len(await redis_client.smembers_strings(PENDING_EDGE_TAGS_KEY)),
            }

    lock_ttl = max(10, int(settings.edge_revalidate_flush_seconds) - 2)
    lock_token, _skip_reason = await redis_client.acquire_job_lock(
        FLUSH_LOCK_NAME, ttl_seconds=lock_ttl
    )
    if lock_token is None:
        return {"configured": 1, "locked": 0, "sent": 0, "batches": 0, "failed": 0, "remaining": 0}

    sent = 0
    batches = 0
    failed = 0
    dead_lettered = 0
    remaining = 0
    raw_cap = (
        max_tags_per_cycle
        if max_tags_per_cycle is not None
        else settings.edge_revalidate_max_tags_per_cycle
    )
    cycle_cap = min(MAX_TAGS_PER_REQUEST, max(1, int(raw_cap)))
    timeout_sec = max(
        1.0,
        float(
            request_timeout
            if request_timeout is not None
            else settings.edge_revalidate_request_timeout_seconds
        ),
    )
    try:
        all_tags = sorted(await redis_client.smembers_strings(PENDING_EDGE_TAGS_KEY))
        if not all_tags:
            return {
                "configured": 1,
                "locked": 1,
                "sent": 0,
                "batches": 0,
                "failed": 0,
                "dead_lettered": 0,
                "remaining": 0,
            }

        cycle_tags = all_tags[:cycle_cap]
        remaining = max(0, len(all_tags) - len(cycle_tags))

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=timeout_sec)
        try:
            for offset in range(0, len(cycle_tags), MAX_TAGS_PER_REQUEST):
                chunk = cycle_tags[offset : offset + MAX_TAGS_PER_REQUEST]
                pending_chunk = list(chunk)
                for attempt in range(max_retries + 1):
                    raw_body = json.dumps({"tags": pending_chunk}, separators=(",", ":"))
                    ts = str(int(time.time()))
                    sig = sign_revalidate_payload(secret, ts, raw_body)
                    try:
                        resp = await client.post(
                            url,
                            content=raw_body.encode("utf-8"),
                            timeout=timeout_sec,
                            headers={
                                "Content-Type": "application/json",
                                "X-Revalidate-Timestamp": ts,
                                "X-Revalidate-Signature": sig,
                            },
                        )
                        if 200 <= resp.status_code < 300:
                            await redis_client.srem_strings(PENDING_EDGE_TAGS_KEY, pending_chunk)
                            sent += len(pending_chunk)
                            batches += 1
                            pending_chunk = []
                            break

                        # G1 / G2: Dead-letter ONLY permanent bad-request statuses (400, 413, 422)
                        # into a bounded sorted set with 7-day TTL & oldest-first trimming.
                        if resp.status_code in DEAD_LETTER_HTTP_STATUSES:
                            dl_size, dl_trimmed = await redis_client.zadd_bounded_strings(
                                DEAD_LETTER_EDGE_TAGS_KEY,
                                pending_chunk,
                                max_members=dead_letter_max_members,
                                ttl_seconds=dead_letter_ttl_seconds,
                            )
                            await redis_client.srem_strings(PENDING_EDGE_TAGS_KEY, pending_chunk)
                            dead_lettered += len(pending_chunk)
                            logger.warning(
                                "edge_revalidate_dead_letter",
                                status_code=resp.status_code,
                                tag_count=len(pending_chunk),
                                dead_letter_size=dl_size,
                                sample_tags=[t[:80] for t in pending_chunk[:3]],
                            )
                            if dl_trimmed > 0 or dl_size >= dead_letter_max_members:
                                logger.warning(
                                    "edge_revalidate_dead_letter_capped",
                                    current_size=dl_size,
                                    trimmed=dl_trimmed,
                                    cap=dead_letter_max_members,
                                )
                            pending_chunk = []
                            break

                        # G1: Other 4xx (401/403/404/408/429/etc.) are retryable operational errors;
                        # keep tags in pending queue and log at ERROR level with clear reason.
                        if 400 <= resp.status_code < 500:
                            if resp.status_code in (401, 403):
                                reason = "revalidate secret/auth mismatch"
                            elif resp.status_code == 404:
                                reason = "revalidate URL wrong"
                            elif resp.status_code == 429:
                                reason = "rate limited"
                            else:
                                reason = "retryable client error"

                            retry_after_sec: int | None = None
                            if resp.status_code == 429:
                                retry_after_sec = _parse_retry_after_seconds(
                                    resp.headers.get("Retry-After")
                                )
                                if retry_after_sec is not None:
                                    await redis_client.set_json(
                                        RETRY_AFTER_UNTIL_KEY,
                                        {"until": time.time() + retry_after_sec},
                                        ttl_seconds=retry_after_sec + 5,
                                    )

                            logger.error(
                                "edge_revalidate_retryable_4xx",
                                reason=reason,
                                status_code=resp.status_code,
                                attempt=attempt,
                                tag_count=len(pending_chunk),
                                retry_after_seconds=retry_after_sec,
                            )
                            if resp.status_code == 429 and retry_after_sec is not None:
                                break
                            if attempt < max_retries:
                                await asyncio.sleep(0.5 * (2**attempt))
                            continue

                        # 5xx: if the response lists specific `failed` tags, remove only those
                        # that succeeded and retry/keep the failed ones pending.
                        partial_failed: list[str] | None = None
                        try:
                            data = resp.json()
                            raw_failed = data.get("failed") if isinstance(data, dict) else None
                            if isinstance(raw_failed, list) and all(
                                isinstance(x, str) for x in raw_failed
                            ):
                                failed_set = set(raw_failed) & set(pending_chunk)
                                if failed_set:
                                    succeeded = [t for t in pending_chunk if t not in failed_set]
                                    if succeeded:
                                        await redis_client.srem_strings(
                                            PENDING_EDGE_TAGS_KEY, succeeded
                                        )
                                        sent += len(succeeded)
                                    partial_failed = [t for t in pending_chunk if t in failed_set]
                        except Exception:  # noqa: BLE001
                            partial_failed = None

                        if partial_failed is not None:
                            pending_chunk = partial_failed

                        logger.warning(
                            "edge_revalidate_http_error",
                            status_code=resp.status_code,
                            attempt=attempt,
                            tag_count=len(pending_chunk),
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "edge_revalidate_request_error",
                            error_type=type(exc).__name__,
                            attempt=attempt,
                            tag_count=len(pending_chunk),
                        )
                    if attempt < max_retries:
                        await asyncio.sleep(0.5 * (2**attempt))

                if pending_chunk:
                    failed += len(pending_chunk)
        finally:
            if owns_client:
                await client.aclose()
    finally:
        await redis_client.release_job_lock(FLUSH_LOCK_NAME, lock_token)

    return {
        "configured": 1,
        "locked": 1,
        "sent": sent,
        "batches": batches,
        "failed": failed,
        "dead_lettered": dead_lettered,
        "remaining": remaining + failed,
    }


async def run_revalidation_flusher_loop(stop_event: asyncio.Event) -> None:
    """Lifespan background loop flushing pending edge revalidation tags every 30s."""
    interval = max(5, int(settings.edge_revalidate_flush_seconds))
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            break
        except TimeoutError:
            pass
        try:
            await flush_pending_edge_revalidations()
        except Exception as exc:  # noqa: BLE001
            logger.error("edge_revalidate_loop_error", error_type=type(exc).__name__)


ensure_session_hooks()
