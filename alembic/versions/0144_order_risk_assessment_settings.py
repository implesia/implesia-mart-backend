"""Phase 1 (F1): risk scoring thresholds, advance-on-high-risk override & phone velocity index.

Revision ID: 0144
Revises: 0143
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0144"
down_revision: str | None = "0143"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipping_settings",
        sa.Column("risk_min_finished_parcels", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("risk_high_success_below_pct", sa.Integer(), nullable=False, server_default="50"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "risk_medium_success_below_pct", sa.Integer(), nullable=False, server_default="80"
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("risk_own_db_rto_high_count", sa.Integer(), nullable=False, server_default="2"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("risk_own_db_rto_medium_count", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("risk_velocity_24h_limit", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "risk_require_advance_on_high",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("risk_cache_retention_hours", sa.Integer(), nullable=False, server_default="72"),
    )

    op.add_column(
        "orders",
        sa.Column("risk_advance_override_reason", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("risk_advance_override_by", sa.Uuid(), nullable=True),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.create_foreign_key(
            "fk_orders_risk_advance_override_by_users",
            "orders",
            "users",
            ["risk_advance_override_by"],
            ["id"],
            ondelete="SET NULL",
        )
    op.add_column(
        "orders",
        sa.Column("risk_advance_override_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_orders_risk_advance_override_by", "orders", ["risk_advance_override_by"])
    op.create_index("ix_orders_phone_created_at", "orders", ["phone", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_orders_phone_created_at", table_name="orders")
    op.drop_index("ix_orders_risk_advance_override_by", table_name="orders")
    op.drop_column("orders", "risk_advance_override_at")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint("fk_orders_risk_advance_override_by_users", "orders", type_="foreignkey")
    op.drop_column("orders", "risk_advance_override_by")
    op.drop_column("orders", "risk_advance_override_reason")

    op.drop_column("dropshipping_settings", "risk_cache_retention_hours")
    op.drop_column("dropshipping_settings", "risk_require_advance_on_high")
    op.drop_column("dropshipping_settings", "risk_velocity_24h_limit")
    op.drop_column("dropshipping_settings", "risk_own_db_rto_medium_count")
    op.drop_column("dropshipping_settings", "risk_own_db_rto_high_count")
    op.drop_column("dropshipping_settings", "risk_medium_success_below_pct")
    op.drop_column("dropshipping_settings", "risk_high_success_below_pct")
    op.drop_column("dropshipping_settings", "risk_min_finished_parcels")
