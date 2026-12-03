"""Background scheduler job configurations and execution run history."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Boolean, DateTime, Index, Integer, String, func, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.db.base import Base, UUIDPrimaryKeyMixin


class ScheduledJobStatus(StrEnum):
    RUNNING = "running"
    SUCCESS = "success"
    ERROR = "error"
    SKIPPED_LOCK = "skipped_lock"
    SKIPPED_REDIS = "skipped_redis"


class ScheduledJobConfig(Base):
    """Per-job schedule configuration editable from the Admin Scheduler page."""

    __tablename__ = "scheduled_job_configs"

    job_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    schedule_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default="interval", server_default="interval"
    )
    interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_hour_dhaka: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_minute_dhaka: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ScheduledJobRun(UUIDPrimaryKeyMixin, Base):
    """Append-only execution log for every background scheduler job run."""

    __tablename__ = "scheduled_job_runs"
    __table_args__ = (Index("ix_scheduled_job_runs_job_started", "job_name", "started_at"),)

    job_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ScheduledJobStatus.RUNNING.value,
        server_default=ScheduledJobStatus.RUNNING.value,
    )
    counts: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=dict,
    )
    error_summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
