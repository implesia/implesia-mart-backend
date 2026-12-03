"""Phase 6B: customer_return_requests table for self-service return/replacement tracking.

Revision ID: 0128
Revises: 0127
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0128"
down_revision = "0127"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_return_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "request_type",
            sa.String(length=24),
            nullable=False,
            server_default="return",
        ),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("photo_keys_json", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("admin_note", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "request_type IN ('return', 'replacement')",
            name="ck_customer_return_requests_type_known",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'completed')",
            name="ck_customer_return_requests_status_known",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_customer_return_requests_order_id", "customer_return_requests", ["order_id"]
    )
    op.create_index(
        "ix_customer_return_requests_user_id", "customer_return_requests", ["user_id"]
    )
    op.create_index(
        "ix_customer_return_requests_status", "customer_return_requests", ["status"]
    )


def downgrade() -> None:
    op.drop_index("ix_customer_return_requests_status", table_name="customer_return_requests")
    op.drop_index("ix_customer_return_requests_user_id", table_name="customer_return_requests")
    op.drop_index("ix_customer_return_requests_order_id", table_name="customer_return_requests")
    op.drop_table("customer_return_requests")
