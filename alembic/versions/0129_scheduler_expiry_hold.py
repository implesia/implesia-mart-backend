"""Phase 3B: scheduler job configs/runs, expiry reminders, order hold & awaiting-partner reminders.

Revision ID: 0129
Revises: 0128
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0129"
down_revision: str | None = "0128"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

    # 1. scheduled_job_configs
    op.create_table(
        "scheduled_job_configs",
        sa.Column("job_name", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("schedule_type", sa.String(length=24), nullable=False, server_default="interval"),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("run_hour_dhaka", sa.Integer(), nullable=True),
        sa.Column("run_minute_dhaka", sa.Integer(), nullable=True),
        sa.Column("description", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(length=24), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("job_name"),
    )

    # 2. scheduled_job_runs
    op.create_table(
        "scheduled_job_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_name", sa.String(length=64), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="running"),
        sa.Column("counts", json_type, nullable=False),
        sa.Column("error_summary", sa.String(length=500), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_scheduled_job_runs_job_name", "scheduled_job_runs", ["job_name"])
    op.create_index("ix_scheduled_job_runs_started_at", "scheduled_job_runs", ["started_at"])
    op.create_index(
        "ix_scheduled_job_runs_job_started",
        "scheduled_job_runs",
        ["job_name", "started_at"],
    )

    # 3. dropshipper_account_events (append-only timeline for reminders & holds)
    op.create_table(
        "dropshipper_account_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dropshipper_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False, server_default="system"),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("plan_id", sa.Uuid(), nullable=True),
        sa.Column("amount", sa.Integer(), nullable=True),
        sa.Column("method", sa.String(length=32), nullable=True),
        sa.Column("reference", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("metadata", json_type, nullable=False),
        sa.CheckConstraint(
            "actor_type IN ('partner', 'admin', 'system')",
            name="ck_dropshipper_account_events_account_event_actor_type_known",
        ),
        sa.ForeignKeyConstraint(["dropshipper_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["plan_id"], ["dropshipper_plans.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dropshipper_account_events_dropshipper_id",
        "dropshipper_account_events",
        ["dropshipper_id"],
    )
    op.create_index(
        "ix_dropshipper_account_events_event_type",
        "dropshipper_account_events",
        ["event_type"],
    )
    op.create_index(
        "ix_dropshipper_account_events_occurred_at",
        "dropshipper_account_events",
        ["occurred_at"],
    )
    op.create_index(
        "ix_dropshipper_account_events_dropshipper_occurred",
        "dropshipper_account_events",
        ["dropshipper_id", "occurred_at"],
    )

    # 4. Additive columns on dropshipping_settings
    op.add_column(
        "dropshipping_settings",
        sa.Column("subscription_grace_days", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "subscription_expiry_policy",
            sa.String(length=32),
            nullable=False,
            server_default="downgrade_to_free",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "expiry_reminder_days",
            sa.String(length=64),
            nullable=False,
            server_default="7,3,1",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "pending_partner_remind_hours", sa.Integer(), nullable=False, server_default="24"
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "pending_partner_autocancel_hours", sa.Integer(), nullable=False, server_default="48"
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("launch_free_mode", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    # 5. Additive columns on dropshipper_subscriptions
    op.add_column(
        "dropshipper_subscriptions",
        sa.Column("warned_expired_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "dropshipper_subscriptions",
        sa.Column("warned_grace_last_day_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "dropshipper_subscriptions",
        sa.Column("order_hold_active", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "dropshipper_subscriptions",
        sa.Column("order_hold_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "dropshipper_subscriptions",
        sa.Column("order_hold_notified_admin_at", sa.DateTime(timezone=True), nullable=True),
    )

    # 6. Additive column on orders
    op.add_column(
        "orders",
        sa.Column("partner_reminded_24h_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("orders", "partner_reminded_24h_at")

    op.drop_column("dropshipper_subscriptions", "order_hold_notified_admin_at")
    op.drop_column("dropshipper_subscriptions", "order_hold_started_at")
    op.drop_column("dropshipper_subscriptions", "order_hold_active")
    op.drop_column("dropshipper_subscriptions", "warned_grace_last_day_at")
    op.drop_column("dropshipper_subscriptions", "warned_expired_at")

    op.drop_column("dropshipping_settings", "launch_free_mode")
    op.drop_column("dropshipping_settings", "pending_partner_autocancel_hours")
    op.drop_column("dropshipping_settings", "pending_partner_remind_hours")
    op.drop_column("dropshipping_settings", "expiry_reminder_days")
    op.drop_column("dropshipping_settings", "subscription_expiry_policy")
    op.drop_column("dropshipping_settings", "subscription_grace_days")

    op.drop_index(
        "ix_dropshipper_account_events_dropshipper_occurred",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_occurred_at",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_event_type",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_dropshipper_id",
        table_name="dropshipper_account_events",
    )
    op.drop_table("dropshipper_account_events")

    op.drop_index("ix_scheduled_job_runs_job_started", table_name="scheduled_job_runs")
    op.drop_index("ix_scheduled_job_runs_started_at", table_name="scheduled_job_runs")
    op.drop_index("ix_scheduled_job_runs_job_name", table_name="scheduled_job_runs")
    op.drop_table("scheduled_job_runs")
    op.drop_table("scheduled_job_configs")
