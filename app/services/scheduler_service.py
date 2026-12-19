"""In-process async background scheduler with Redis distributed locks and run history."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.models.scheduler import ScheduledJobConfig, ScheduledJobRun, ScheduledJobStatus
from app.services import dropship_expiry_service
from app.services.redis_client import redis_client

logger = get_logger(__name__)
DHAKA_TZ = ZoneInfo("Asia/Dhaka")

JobHandler = Callable[[AsyncSession, datetime | None], Awaitable[dict[str, int]]]

DEFAULT_JOBS: tuple[dict[str, Any], ...] = (
    {
        "job_name": "plan_expiry_reminders",
        "enabled": True,
        "schedule_type": "interval",
        "interval_minutes": 60,
        "run_hour_dhaka": None,
        "run_minute_dhaka": None,
        "description": (
            "Hourly plan expiry reminders (7/3/1d, expired today, grace ending) & order-hold check."
        ),
    },
    {
        "job_name": "admin_expiry_digest",
        "enabled": True,
        "schedule_type": "daily_dhaka",
        "interval_minutes": None,
        "run_hour_dhaka": 9,
        "run_minute_dhaka": 0,
        "description": "Daily admin digest of partner subscriptions expiring in the next 7 days.",
    },
    {
        "job_name": "pending_partner_orders",
        "enabled": True,
        "schedule_type": "interval",
        "interval_minutes": 60,
        "run_hour_dhaka": None,
        "run_minute_dhaka": None,
        "description": (
            "Hourly check for awaiting-partner orders: 24h reminder & auto-cancel after timeout."
        ),
    },
    {
        "job_name": "nightly_telegram_summary",
        "enabled": True,
        "schedule_type": "daily_dhaka",
        "interval_minutes": None,
        "run_hour_dhaka": 21,
        "run_minute_dhaka": 0,
        "description": "Nightly Telegram operations summary (default 21:00 Asia/Dhaka).",
    },
    {
        "job_name": "wallet_ledger_reconciliation",
        "enabled": True,
        "schedule_type": "daily_dhaka",
        "interval_minutes": None,
        "run_hour_dhaka": 3,
        "run_minute_dhaka": 0,
        "description": (
            "Daily wallet ledger reconciliation against stored partner balances (alerts on drift)."
        ),
    },
    {
        "job_name": "premium_grace_sweep",
        "enabled": True,
        "schedule_type": "interval",
        "interval_minutes": 60,
        "run_hour_dhaka": None,
        "run_minute_dhaka": None,
        "description": (
            "Hourly sweep of candidate partner stores for premium template grace expiry "
            "& domain suspension."
        ),
    },
    {
        "job_name": "custom_domain_sync",
        "enabled": True,
        "schedule_type": "interval",
        "interval_minutes": 15,
        "run_hour_dhaka": None,
        "run_minute_dhaka": None,
        "description": (
            "Every 15 min: poll pending/verifying custom domains & clean up abandoned hostnames."
        ),
    },
)


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


async def _run_plan_expiry(db: AsyncSession, now: datetime | None) -> dict[str, int]:
    return await dropship_expiry_service.run_plan_expiry_reminders_job(db, now=now)


async def _run_admin_digest(db: AsyncSession, now: datetime | None) -> dict[str, int]:
    return await dropship_expiry_service.run_admin_expiry_digest_job(db, now=now)


async def _run_pending_partner(db: AsyncSession, now: datetime | None) -> dict[str, int]:
    return await dropship_expiry_service.run_pending_partner_orders_job(db, now=now)


async def _run_nightly_summary(db: AsyncSession, now: datetime | None) -> dict[str, int]:
    return await dropship_expiry_service.run_nightly_telegram_summary_job(db, now=now)


async def _run_wallet_reconciliation(db: AsyncSession, now: datetime | None) -> dict[str, int]:
    from app.services import dropship_wallet_service

    _ = now
    report = await dropship_wallet_service.reconcile_all_wallets(db, notify_on_mismatch=True)
    return {
        "checked_partners": report.checked_partners,
        "mismatches_count": report.mismatches_count,
    }


async def _run_premium_grace_sweep(db: AsyncSession, now: datetime | None) -> dict[str, int]:
    from app.services import storefront_grace_service

    return await storefront_grace_service.run_premium_grace_sweep(db, now=now)


async def _run_custom_domain_sync(db: AsyncSession, now: datetime | None) -> dict[str, int]:
    from app.services import storefront_domain_service

    return await storefront_domain_service.run_custom_domain_sync(db, now=now)


JOB_REGISTRY: dict[str, JobHandler] = {
    "plan_expiry_reminders": _run_plan_expiry,
    "admin_expiry_digest": _run_admin_digest,
    "pending_partner_orders": _run_pending_partner,
    "nightly_telegram_summary": _run_nightly_summary,
    "wallet_ledger_reconciliation": _run_wallet_reconciliation,
    "premium_grace_sweep": _run_premium_grace_sweep,
    "custom_domain_sync": _run_custom_domain_sync,
}

JOB_TITLES: dict[str, str] = {
    "plan_expiry_reminders": "Plan Expiry Reminders & Order Hold",
    "admin_expiry_digest": "Admin 7-Day Expiry Digest",
    "pending_partner_orders": "Pending-Partner Order Reminders & Auto-Cancel",
    "nightly_telegram_summary": "Nightly Telegram Operations Summary",
    "wallet_ledger_reconciliation": "Wallet Ledger Reconciliation",
    "premium_grace_sweep": "Premium Template Grace & Domain Sweep",
    "custom_domain_sync": "Custom Domain Verification Sync",
}


def job_title(job_name: str) -> str:
    """Return human-readable title for a registered job name."""
    return JOB_TITLES.get(job_name, job_name.replace("_", " ").title())


async def ensure_default_job_configs(db: AsyncSession) -> list[ScheduledJobConfig]:
    existing = {row.job_name: row for row in (await db.scalars(select(ScheduledJobConfig))).all()}
    created = False
    for spec in DEFAULT_JOBS:
        if spec["job_name"] not in existing:
            row = ScheduledJobConfig(**spec)
            db.add(row)
            existing[spec["job_name"]] = row
            created = True
    if created:
        await db.commit()
    return list(
        (
            await db.scalars(select(ScheduledJobConfig).order_by(ScheduledJobConfig.job_name.asc()))
        ).all()
    )


def is_job_due(cfg: ScheduledJobConfig, now: datetime) -> bool:
    """Return True if a job config should execute at ``now``."""
    if not cfg.enabled:
        return False

    now_utc = _utc(now)
    if cfg.schedule_type == "interval":
        interval = max(5, int(cfg.interval_minutes or 60))
        if cfg.last_run_at is None:
            return True
        return (now_utc - _utc(cfg.last_run_at)) >= timedelta(minutes=interval)

    # daily_dhaka
    dhaka_now = now_utc.astimezone(DHAKA_TZ)
    target_hour = int(cfg.run_hour_dhaka if cfg.run_hour_dhaka is not None else 21)
    target_min = int(cfg.run_minute_dhaka if cfg.run_minute_dhaka is not None else 0)
    if (dhaka_now.hour, dhaka_now.minute) < (target_hour, target_min):
        return False
    if cfg.last_run_at is None:
        return True
    last_dhaka = _utc(cfg.last_run_at).astimezone(DHAKA_TZ)
    return last_dhaka.date() < dhaka_now.date()


async def execute_job(
    job_name: str,
    *,
    db: AsyncSession | None = None,
    now: datetime | None = None,
    lock_ttl_seconds: int = 300,
) -> ScheduledJobRun:
    """Execute one registered job under a distributed Redis lock and record run history."""
    handler = JOB_REGISTRY.get(job_name)
    if handler is None:
        raise NotFoundError(f"Unknown scheduled job: {job_name}")

    owns_session = db is None
    session = db if db is not None else SessionLocal()
    started = _utc(now) if now is not None else datetime.now(UTC)

    try:
        await ensure_default_job_configs(session)
        cfg = await session.get(ScheduledJobConfig, job_name)

        token, skip_reason = await redis_client.acquire_job_lock(
            job_name, ttl_seconds=lock_ttl_seconds
        )
        if token is None:
            skip_status = (
                ScheduledJobStatus.SKIPPED_REDIS.value
                if skip_reason == "redis_unavailable"
                else ScheduledJobStatus.SKIPPED_LOCK.value
            )
            run = ScheduledJobRun(
                job_name=job_name,
                started_at=started,
                finished_at=started,
                status=skip_status,
                counts={},
                error_summary=skip_reason,
            )
            session.add(run)
            if cfg is not None:
                cfg.last_status = skip_status
            await session.commit()
            await session.refresh(run)
            return run

        run = ScheduledJobRun(
            job_name=job_name,
            started_at=started,
            status=ScheduledJobStatus.RUNNING.value,
            counts={},
        )
        session.add(run)
        await session.flush()

        try:
            counts = await handler(session, now)
            finished = datetime.now(UTC) if now is None else _utc(now)
            run.finished_at = finished
            run.status = ScheduledJobStatus.SUCCESS.value
            run.counts = counts
            if cfg is not None:
                cfg.last_run_at = finished
                cfg.last_status = ScheduledJobStatus.SUCCESS.value
            await session.commit()
            await session.refresh(run)
            logger.info("scheduler_job_completed", job_name=job_name, counts=counts)
            return run
        except Exception as exc:
            await session.rollback()
            finished = datetime.now(UTC)
            err_msg = f"{type(exc).__name__}: {str(exc)[:400]}"
            logger.warning("scheduler_job_failed", job_name=job_name, error=type(exc).__name__)
            err_run = ScheduledJobRun(
                job_name=job_name,
                started_at=started,
                finished_at=finished,
                status=ScheduledJobStatus.ERROR.value,
                counts={},
                error_summary=err_msg[:500],
            )
            session.add(err_run)
            cfg_after = await session.get(ScheduledJobConfig, job_name)
            if cfg_after is not None:
                cfg_after.last_run_at = finished
                cfg_after.last_status = ScheduledJobStatus.ERROR.value
            await session.commit()
            await session.refresh(err_run)
            return err_run
        finally:
            await redis_client.release_job_lock(job_name, token)
    finally:
        if owns_session:
            await session.close()


class BackgroundScheduler:
    """In-process async tick loop (60s cadence) started with FastAPI lifespan."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        if settings.environment == "test":
            return
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="implesia_scheduler")
        logger.info("scheduler_started")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop_event.set()
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        logger.info("scheduler_stopped")

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.tick()
            except Exception as exc:
                logger.warning("scheduler_tick_error", error=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=60.0)

    async def tick(self, *, now: datetime | None = None) -> list[str]:
        """Check all enabled jobs and execute any that are due."""
        executed: list[str] = []
        now_dt = _utc(now) if now is not None else datetime.now(UTC)
        async with SessionLocal() as db:
            configs = await ensure_default_job_configs(db)
            due_names = [c.job_name for c in configs if is_job_due(c, now_dt)]
        for name in due_names:
            await execute_job(name, now=now_dt)
            executed.append(name)
        return executed


scheduler = BackgroundScheduler()
