"""Pydantic schemas for Admin Background Scheduler management & run history."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ScheduledJobConfigRead(BaseModel):
    job_name: str
    title: str = ""
    enabled: bool
    schedule_type: str
    interval_minutes: int | None
    run_hour_dhaka: int | None
    run_minute_dhaka: int | None
    description: str
    last_run_at: datetime | None
    last_status: str | None
    updated_at: datetime


class ScheduledJobConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=5, le=1440)
    run_hour_dhaka: int | None = Field(default=None, ge=0, le=23)
    run_minute_dhaka: int | None = Field(default=None, ge=0, le=59)


class ScheduledJobRunRead(BaseModel):
    id: uuid.UUID
    job_name: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    counts: dict[str, Any]
    error_summary: str | None


class AdminSchedulerOverviewResponse(BaseModel):
    jobs: list[ScheduledJobConfigRead]
    recent_runs: list[ScheduledJobRunRead]
