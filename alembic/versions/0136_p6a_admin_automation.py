"""Phase 6A: bulk pricing undo batches, eligibility/risk settings & call-to-confirm threshold.

Revision ID: 0136
Revises: 0135
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0136"
down_revision = "0135"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "auto_forward_eligible_min_delivered",
            sa.Integer(),
            nullable=False,
            server_default="5",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "auto_forward_eligible_max_rto_percent",
            sa.Integer(),
            nullable=False,
            server_default="20",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "auto_suspend_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "auto_suspend_min_orders",
            sa.Integer(),
            nullable=False,
            server_default="10",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "auto_suspend_max_rto_percent",
            sa.Integer(),
            nullable=False,
            server_default="45",
        ),
    )
    op.add_column(
        "dropshipping_settings",
        sa.Column(
            "new_partner_call_confirm_orders",
            sa.Integer(),
            nullable=False,
            server_default="3",
        ),
    )

    op.create_table(
        "dropship_catalog_change_batches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("action_type", sa.String(length=40), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("changes_json", sa.JSON(), nullable=False),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("undone_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["undone_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dropship_catalog_change_batches_created_at",
        "dropship_catalog_change_batches",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_dropship_catalog_change_batches_created_at",
        table_name="dropship_catalog_change_batches",
    )
    op.drop_table("dropship_catalog_change_batches")
    op.drop_column("dropshipping_settings", "new_partner_call_confirm_orders")
    op.drop_column("dropshipping_settings", "auto_suspend_max_rto_percent")
    op.drop_column("dropshipping_settings", "auto_suspend_min_orders")
    op.drop_column("dropshipping_settings", "auto_suspend_enabled")
    op.drop_column("dropshipping_settings", "auto_forward_eligible_max_rto_percent")
    op.drop_column("dropshipping_settings", "auto_forward_eligible_min_delivered")
