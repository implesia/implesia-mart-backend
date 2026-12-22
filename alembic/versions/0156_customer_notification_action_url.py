"""Add nullable action_url on customer_notifications.

Additive only. Existing notification rows stay NULL. No backfill, no drops,
no renames, and no user data is modified.

Revision ID: 0156
Revises: 0155
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0156"
down_revision: str | None = "0155"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _column_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {col["name"] for col in inspector.get_columns("customer_notifications")}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _column_names()
    if "action_url" in cols:
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("customer_notifications") as batch_op:
            batch_op.add_column(sa.Column("action_url", sa.String(length=500), nullable=True))
        return
    op.add_column(
        "customer_notifications",
        sa.Column("action_url", sa.String(length=500), nullable=True),
    )


def downgrade() -> None:
    bind = op.get_bind()
    cols = _column_names()
    if "action_url" not in cols:
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("customer_notifications") as batch_op:
            batch_op.drop_column("action_url")
        return
    op.drop_column("customer_notifications", "action_url")
