"""Phase 4A: subscription periods, account event timeline, plan config & launch free mode.

Revision ID: 0128
Revises: 0127
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0128"
down_revision: str | None = "0127"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Additive columns on dropshipper_plans
    op.add_column(
        "dropshipper_plans",
        sa.Column("name_bn", sa.String(length=80), nullable=False, server_default=""),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("description_bn", sa.String(length=400), nullable=False, server_default=""),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("monthly_price_tbd", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("yearly_price_tbd", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("max_templates", sa.Integer(), nullable=True),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column(
            "allow_ad_profit_analytics",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column(
            "allow_priority_support",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "dropshipper_plans",
        sa.Column("highlight_badge", sa.String(length=60), nullable=True),
    )

    # 2. Additive columns on dropshipping_settings (grace days + launch free mode)
    op.add_column(
        "dropshipping_settings",
        sa.Column("subscription_grace_days", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("launch_free_mode", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("launch_notice_days", sa.Integer(), nullable=False, server_default="14"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("launch_free_ends_at", sa.DateTime(timezone=True), nullable=True),
    )

    # 3. Append-only dropshipper_subscription_periods
    op.create_table(
        "dropshipper_subscription_periods",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dropshipper_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False, server_default="monthly"),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("amount", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("payment_method", sa.String(length=32), nullable=False),
        sa.Column("payment_reference", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "billing_cycle IN ('monthly', 'yearly')",
            name="ck_dropshipper_subscription_periods_period_billing_cycle_known",
        ),
        sa.CheckConstraint(
            "amount >= 0",
            name="ck_dropshipper_subscription_periods_period_amount_non_negative",
        ),
        sa.ForeignKeyConstraint(["dropshipper_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["plan_id"], ["dropshipper_plans.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["approved_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dropshipper_subscription_periods_dropshipper_id",
        "dropshipper_subscription_periods",
        ["dropshipper_id"],
    )
    op.create_index(
        "ix_dropshipper_subscription_periods_plan_id",
        "dropshipper_subscription_periods",
        ["plan_id"],
    )
    op.create_index(
        "ix_dropshipper_subscription_periods_approved_by",
        "dropshipper_subscription_periods",
        ["approved_by"],
    )
    op.create_index(
        "ix_dropshipper_subscription_periods_created_at",
        "dropshipper_subscription_periods",
        ["created_at"],
    )
    op.create_index(
        "ix_dropshipper_sub_periods_dropshipper_created",
        "dropshipper_subscription_periods",
        ["dropshipper_id", "created_at"],
    )

    # 4. Append-only dropshipper_account_events
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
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
        "ix_dropshipper_account_events_actor_user_id",
        "dropshipper_account_events",
        ["actor_user_id"],
    )
    op.create_index(
        "ix_dropshipper_account_events_occurred_at",
        "dropshipper_account_events",
        ["occurred_at"],
    )
    op.create_index(
        "ix_dropshipper_account_events_plan_id",
        "dropshipper_account_events",
        ["plan_id"],
    )
    op.create_index(
        "ix_dropshipper_account_events_event_type",
        "dropshipper_account_events",
        ["event_type"],
    )
    op.create_index(
        "ix_dropshipper_account_events_dropshipper_occurred",
        "dropshipper_account_events",
        ["dropshipper_id", "occurred_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_dropshipper_account_events_dropshipper_occurred",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_event_type",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_plan_id",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_occurred_at",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_actor_user_id",
        table_name="dropshipper_account_events",
    )
    op.drop_index(
        "ix_dropshipper_account_events_dropshipper_id",
        table_name="dropshipper_account_events",
    )
    op.drop_table("dropshipper_account_events")

    op.drop_index(
        "ix_dropshipper_sub_periods_dropshipper_created",
        table_name="dropshipper_subscription_periods",
    )
    op.drop_index(
        "ix_dropshipper_subscription_periods_created_at",
        table_name="dropshipper_subscription_periods",
    )
    op.drop_index(
        "ix_dropshipper_subscription_periods_approved_by",
        table_name="dropshipper_subscription_periods",
    )
    op.drop_index(
        "ix_dropshipper_subscription_periods_plan_id",
        table_name="dropshipper_subscription_periods",
    )
    op.drop_index(
        "ix_dropshipper_subscription_periods_dropshipper_id",
        table_name="dropshipper_subscription_periods",
    )
    op.drop_table("dropshipper_subscription_periods")

    op.drop_column("dropshipping_settings", "launch_free_ends_at")
    op.drop_column("dropshipping_settings", "launch_notice_days")
    op.drop_column("dropshipping_settings", "launch_free_mode")
    op.drop_column("dropshipping_settings", "subscription_grace_days")

    op.drop_column("dropshipper_plans", "highlight_badge")
    op.drop_column("dropshipper_plans", "is_public")
    op.drop_column("dropshipper_plans", "allow_priority_support")
    op.drop_column("dropshipper_plans", "allow_ad_profit_analytics")
    op.drop_column("dropshipper_plans", "max_templates")
    op.drop_column("dropshipper_plans", "yearly_price_tbd")
    op.drop_column("dropshipper_plans", "monthly_price_tbd")
    op.drop_column("dropshipper_plans", "description_bn")
    op.drop_column("dropshipper_plans", "name_bn")
