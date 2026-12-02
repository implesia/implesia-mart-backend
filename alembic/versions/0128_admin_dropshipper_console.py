"""Add admin notes, subscription periods, account events & order_hold_active.

Revision ID: 0128
Revises: 0127
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0128"
down_revision: str | None = "0127"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_subscriptions",
        sa.Column(
            "order_hold_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    op.create_table(
        "dropshipper_subscription_periods",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "dropshipper_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "plan_id",
            sa.Uuid(),
            sa.ForeignKey("dropshipper_plans.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("plan_slug", sa.String(length=32), nullable=False),
        sa.Column("plan_name", sa.String(length=80), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="manual_payment"),
        sa.Column("payment_method", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("transaction_id", sa.String(length=120), nullable=False, server_default=""),
        sa.Column(
            "payment_request_id",
            sa.Uuid(),
            sa.ForeignKey("dropshipper_plan_payment_requests.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column(
            "granted_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("note", sa.String(length=500), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "billing_cycle IN ('monthly', 'yearly')",
            name="ck_dropshipper_subscription_periods_period_cycle_known",
        ),
        sa.CheckConstraint(
            "amount >= 0",
            name="ck_dropshipper_subscription_periods_period_amount_non_negative",
        ),
    )
    op.create_index(
        "ix_ds_sub_periods_dropshipper_started",
        "dropshipper_subscription_periods",
        ["dropshipper_id", "started_at"],
    )
    op.create_index(
        "ix_ds_sub_periods_ends_at",
        "dropshipper_subscription_periods",
        ["ends_at"],
    )

    op.create_table(
        "dropshipper_account_events",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "dropshipper_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column(
            "actor_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("summary", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("details_json", sa.String(length=4000), nullable=False, server_default="{}"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_ds_account_events_dropshipper_created",
        "dropshipper_account_events",
        ["dropshipper_id", "created_at"],
    )
    op.create_index(
        "ix_ds_account_events_type_created",
        "dropshipper_account_events",
        ["event_type", "created_at"],
    )

    op.create_table(
        "dropshipper_admin_notes",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "profile_id",
            sa.Uuid(),
            sa.ForeignKey("dropshipper_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dropshipper_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "author_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("body", sa.String(length=2000), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_dropshipper_admin_notes_profile_created",
        "dropshipper_admin_notes",
        ["profile_id", "created_at"],
    )
    op.create_index(
        "ix_dropshipper_admin_notes_dropshipper_id",
        "dropshipper_admin_notes",
        ["dropshipper_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_dropshipper_admin_notes_dropshipper_id", table_name="dropshipper_admin_notes")
    op.drop_index(
        "ix_dropshipper_admin_notes_profile_created", table_name="dropshipper_admin_notes"
    )
    op.drop_table("dropshipper_admin_notes")

    op.drop_index("ix_ds_account_events_type_created", table_name="dropshipper_account_events")
    op.drop_index(
        "ix_ds_account_events_dropshipper_created", table_name="dropshipper_account_events"
    )
    op.drop_table("dropshipper_account_events")

    op.drop_index("ix_ds_sub_periods_ends_at", table_name="dropshipper_subscription_periods")
    op.drop_index(
        "ix_ds_sub_periods_dropshipper_started", table_name="dropshipper_subscription_periods"
    )
    op.drop_table("dropshipper_subscription_periods")

    op.drop_column("dropshipper_subscriptions", "order_hold_active")
