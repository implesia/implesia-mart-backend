"""Additive migration for Phase 13: 7-day premium downgrade grace columns on dropshipper_stores.

Revision ID: 0142
Revises: 0141
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0142"
down_revision = "0141"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_stores",
        sa.Column("premium_grace_ends_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "dropshipper_stores",
        sa.Column("premium_grace_reminded_day", sa.Integer(), nullable=True),
    )
    op.add_column(
        "dropshipper_stores",
        sa.Column(
            "last_free_template_key",
            sa.String(length=48),
            nullable=False,
            server_default="modern_tech",
        ),
    )
    op.add_column(
        "dropshipper_stores",
        sa.Column("downgraded_from_template_key", sa.String(length=48), nullable=True),
    )
    op.create_index(
        "ix_dropshipper_stores_premium_grace_ends_at",
        "dropshipper_stores",
        ["premium_grace_ends_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_dropshipper_stores_premium_grace_ends_at",
        table_name="dropshipper_stores",
    )
    op.drop_column("dropshipper_stores", "downgraded_from_template_key")
    op.drop_column("dropshipper_stores", "last_free_template_key")
    op.drop_column("dropshipper_stores", "premium_grace_reminded_day")
    op.drop_column("dropshipper_stores", "premium_grace_ends_at")
