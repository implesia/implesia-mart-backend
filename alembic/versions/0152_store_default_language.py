"""Add default_language column to dropshipper_stores (QA Phase 7, B-10).

Revision ID: 0152
Revises: 0151
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0152"
down_revision = "0151"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("dropshipper_stores")}
    if "default_language" not in cols:
        op.add_column(
            "dropshipper_stores",
            sa.Column(
                "default_language",
                sa.String(length=5),
                nullable=False,
                server_default="bn",
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("dropshipper_stores")}
    if "default_language" in cols:
        op.drop_column("dropshipper_stores", "default_language")
