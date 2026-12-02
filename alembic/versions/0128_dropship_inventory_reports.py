"""Add dropship inventory report settings and catalog import batch undo table.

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
        "dropshipping_settings",
        sa.Column(
            "notify_partners_on_low_stock",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("low_stock_threshold", sa.Integer(), nullable=False, server_default="5"),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column("default_reorder_lead_days", sa.Integer(), nullable=False, server_default="7"),
    )

    op.create_table(
        "dropship_catalog_import_batches",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False, server_default=""),
        sa.Column(
            "actor_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("rows_updated", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("snapshot_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "undone_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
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
        "ix_ds_catalog_import_batches_created",
        "dropship_catalog_import_batches",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ds_catalog_import_batches_created", table_name="dropship_catalog_import_batches"
    )
    op.drop_table("dropship_catalog_import_batches")
    op.drop_column("dropshipping_settings", "default_reorder_lead_days")
    op.drop_column("dropshipping_settings", "low_stock_threshold")
    op.drop_column("dropshipping_settings", "notify_partners_on_low_stock")
