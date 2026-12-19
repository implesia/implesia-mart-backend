"""Admin background scheduler endpoints: inspect jobs & runs, edit schedule, trigger manually."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.deps import DbSession, no_store, require_module_access
from app.core.exceptions import NotFoundError
from app.models.audit_event import AuditAction
from app.models.scheduler import ScheduledJobConfig, ScheduledJobRun
from app.models.user import User
from app.schemas.scheduler import (
    AdminSchedulerOverviewResponse,
    ScheduledJobConfigRead,
    ScheduledJobConfigUpdate,
    ScheduledJobRunRead,
)
from app.services import audit_service, scheduler_service

RequireDropshippingRead = Annotated[User, Depends(require_module_access("dropshipping", "read"))]
RequireDropshippingWrite = Annotated[User, Depends(require_module_access("dropshipping", "write"))]

router = APIRouter(dependencies=[Depends(no_store)])


def _to_cfg_read(row: ScheduledJobConfig) -> ScheduledJobConfigRead:
    return ScheduledJobConfigRead(
        job_name=row.job_name,
        title=scheduler_service.job_title(row.job_name),
        enabled=row.enabled,
        schedule_type=row.schedule_type,
        interval_minutes=row.interval_minutes,
        run_hour_dhaka=row.run_hour_dhaka,
        run_minute_dhaka=row.run_minute_dhaka,
        description=row.description,
        last_run_at=row.last_run_at,
        last_status=row.last_status,
        updated_at=row.updated_at,
    )


def _to_run_read(row: ScheduledJobRun) -> ScheduledJobRunRead:
    return ScheduledJobRunRead(
        id=row.id,
        job_name=row.job_name,
        started_at=row.started_at,
        finished_at=row.finished_at,
        status=row.status,
        counts=row.counts or {},
        error_summary=row.error_summary,
    )


@router.get("/jobs", response_model=AdminSchedulerOverviewResponse)
async def list_scheduler_jobs(
    db: DbSession,
    _actor: RequireDropshippingRead,
    limit: int = Query(default=30, ge=1, le=200),
) -> AdminSchedulerOverviewResponse:
    configs = await scheduler_service.ensure_default_job_configs(db)
    runs = list(
        (
            await db.scalars(
                select(ScheduledJobRun).order_by(ScheduledJobRun.started_at.desc()).limit(limit)
            )
        ).all()
    )
    return AdminSchedulerOverviewResponse(
        jobs=[_to_cfg_read(c) for c in configs],
        recent_runs=[_to_run_read(r) for r in runs],
    )


@router.patch("/jobs/{job_name}", response_model=ScheduledJobConfigRead)
async def update_scheduler_job(
    job_name: str,
    payload: ScheduledJobConfigUpdate,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> ScheduledJobConfigRead:
    await scheduler_service.ensure_default_job_configs(db)
    cfg = await db.get(ScheduledJobConfig, job_name)
    if cfg is None:
        raise NotFoundError(f"Scheduled job '{job_name}' not found")

    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        if v is not None:
            setattr(cfg, k, v)

    await audit_service.record(
        db,
        actor_id=actor.id,
        action=AuditAction.ADMIN_WRITE,
        target_type="scheduled_job_config",
        target_id=job_name,
        metadata=data,
    )
    await db.commit()
    await db.refresh(cfg)
    return _to_cfg_read(cfg)


@router.post("/jobs/{job_name}/run", response_model=ScheduledJobRunRead)
async def trigger_scheduler_job_now(
    job_name: str,
    db: DbSession,
    actor: RequireDropshippingWrite,
) -> ScheduledJobRunRead:
    # Capture actor_id before execute_job: if the job handler raises and triggers
    # session.rollback(), the ORM `actor` instance on this session becomes expired
    # and reading `actor.id` afterwards raises SQLAlchemy MissingGreenlet (500).
    actor_id = actor.id
    run = await scheduler_service.execute_job(job_name, db=db)
    await audit_service.record(
        db,
        actor_id=actor_id,
        action=AuditAction.ADMIN_WRITE,
        target_type="scheduled_job_run",
        target_id=str(run.id),
        metadata={"job_name": job_name, "status": run.status},
    )
    await db.commit()
    return _to_run_read(run)
