"""Phase 8B regression tests: admin scheduler API, 7 jobs, Redis locks, and expiry settings."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.scheduler import ScheduledJobStatus
from app.models.user import User, UserRole
from app.services import scheduler_service
from app.services.redis_client import redis_client


async def _create_superadmin_headers(client: AsyncClient, db: AsyncSession) -> dict[str, str]:
    suffix = uuid.uuid4().hex[:8]
    admin = User(
        full_name="Scheduler Admin",
        email=f"sched-{suffix}@implesia.com",
        phone=f"0172222{suffix[:4]}",
        password_hash=hash_password("Pass1234!"),
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    db.add(admin)
    await db.commit()
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": "Pass1234!"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.mark.asyncio
async def test_all_default_jobs_registered_and_exposed_with_titles(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _create_superadmin_headers(client, db_session)
    resp = await client.get("/api/v1/admin/scheduler/jobs?limit=50", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    jobs_by_name = {j["job_name"]: j for j in body["jobs"]}

    expected_names = {spec["job_name"] for spec in scheduler_service.DEFAULT_JOBS}
    assert expected_names == set(scheduler_service.JOB_REGISTRY.keys())
    assert expected_names.issubset(set(jobs_by_name.keys()))

    # Guardrail: premium_grace_sweep and custom_domain_sync default to enabled=True
    assert jobs_by_name["premium_grace_sweep"]["enabled"] is True
    assert jobs_by_name["custom_domain_sync"]["enabled"] is True

    # Every job exposes a non-empty human-readable title and valid schedule_type
    for name in expected_names:
        row = jobs_by_name[name]
        assert isinstance(row["title"], str) and len(row["title"].strip()) > 0
        assert row["schedule_type"] in ("interval", "daily_dhaka")


@pytest.mark.asyncio
async def test_patch_scheduler_job_interval_and_daily_dhaka_validation(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _create_superadmin_headers(client, db_session)

    # Interval job update
    r_int = await client.patch(
        "/api/v1/admin/scheduler/jobs/custom_domain_sync",
        headers=headers,
        json={"enabled": False, "interval_minutes": 30},
    )
    assert r_int.status_code == 200, r_int.text
    assert r_int.json()["enabled"] is False
    assert r_int.json()["interval_minutes"] == 30

    # Restore enabled=True
    r_restore = await client.patch(
        "/api/v1/admin/scheduler/jobs/custom_domain_sync",
        headers=headers,
        json={"enabled": True, "interval_minutes": 15},
    )
    assert r_restore.status_code == 200

    # Daily Dhaka job update
    r_daily = await client.patch(
        "/api/v1/admin/scheduler/jobs/nightly_telegram_summary",
        headers=headers,
        json={"enabled": True, "run_hour_dhaka": 22, "run_minute_dhaka": 30},
    )
    assert r_daily.status_code == 200, r_daily.text
    assert r_daily.json()["run_hour_dhaka"] == 22
    assert r_daily.json()["run_minute_dhaka"] == 30

    # Out-of-range interval rejected with 422
    r_bad = await client.patch(
        "/api/v1/admin/scheduler/jobs/custom_domain_sync",
        headers=headers,
        json={"interval_minutes": 1},
    )
    assert r_bad.status_code == 422

    # Unknown job returns 404
    r_404 = await client.patch(
        "/api/v1/admin/scheduler/jobs/does_not_exist",
        headers=headers,
        json={"enabled": False},
    )
    assert r_404.status_code == 404


@pytest.mark.asyncio
async def test_manual_run_now_all_registered_jobs_record_recent_runs(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _create_superadmin_headers(client, db_session)

    for job_name in scheduler_service.JOB_REGISTRY:
        resp = await client.post(
            f"/api/v1/admin/scheduler/jobs/{job_name}/run",
            headers=headers,
        )
        assert resp.status_code == 200, f"{job_name} failed: {resp.text}"
        run = resp.json()
        assert run["job_name"] == job_name
        assert run["status"] == ScheduledJobStatus.SUCCESS.value
        assert run["finished_at"] is not None
        assert isinstance(run["counts"], dict)

    overview = await client.get("/api/v1/admin/scheduler/jobs?limit=50", headers=headers)
    assert overview.status_code == 200
    recent_names = {r["job_name"] for r in overview.json()["recent_runs"]}
    assert set(scheduler_service.JOB_REGISTRY.keys()).issubset(recent_names)


@pytest.mark.asyncio
async def test_scheduler_graceful_redis_unavailable_and_handler_exception(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _create_superadmin_headers(client, db_session)

    # 1. Redis unavailable -> skipped_redis recorded gracefully
    async def fake_redis_down(*_args: Any, **_kwargs: Any) -> tuple[str | None, str | None]:
        return None, "redis_unavailable"

    monkeypatch.setattr(redis_client, "acquire_job_lock", fake_redis_down)
    r_skip = await client.post(
        "/api/v1/admin/scheduler/jobs/wallet_ledger_reconciliation/run",
        headers=headers,
    )
    assert r_skip.status_code == 200, r_skip.text
    assert r_skip.json()["status"] == ScheduledJobStatus.SKIPPED_REDIS.value
    assert r_skip.json()["error_summary"] == "redis_unavailable"

    # 2. Handler raises exception -> rolled back cleanly, recorded as error, lock released
    monkeypatch.undo()
    released: list[str] = []
    orig_release = redis_client.release_job_lock

    async def spy_release(job_name: str, token: str) -> None:
        released.append(job_name)
        await orig_release(job_name, token)

    async def boom_handler(_db: AsyncSession, _now: Any) -> dict[str, int]:
        raise RuntimeError("simulated job failure")

    monkeypatch.setattr(redis_client, "release_job_lock", spy_release)
    monkeypatch.setitem(scheduler_service.JOB_REGISTRY, "admin_expiry_digest", boom_handler)

    r_err = await client.post(
        "/api/v1/admin/scheduler/jobs/admin_expiry_digest/run",
        headers=headers,
    )
    assert r_err.status_code == 200, r_err.text
    body = r_err.json()
    assert body["status"] == ScheduledJobStatus.ERROR.value
    assert "RuntimeError" in (body["error_summary"] or "")
    assert "admin_expiry_digest" in released


@pytest.mark.asyncio
async def test_expiry_policy_settings_roundtrip(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _create_superadmin_headers(client, db_session)
    patch_resp = await client.patch(
        "/api/v1/admin/dropshipping/settings",
        headers=headers,
        json={
            "subscription_expiry_policy": "hold_new_orders",
            "subscription_grace_days": 5,
            "expiry_reminder_days": "10,5,1",
            "pending_partner_remind_hours": 12,
            "pending_partner_autocancel_hours": 36,
            "launch_free_mode": False,
        },
    )
    assert patch_resp.status_code == 200, patch_resp.text
    data = patch_resp.json()
    assert data["subscription_expiry_policy"] == "hold_new_orders"
    assert data["subscription_grace_days"] == 5
    assert data["expiry_reminder_days"] == "10,5,1"
    assert data["pending_partner_remind_hours"] == 12
    assert data["pending_partner_autocancel_hours"] == 36
    assert data["launch_free_mode"] is False
