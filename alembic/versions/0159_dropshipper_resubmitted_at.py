"""Add nullable resubmitted_at timestamp to dropshipper_profiles.

Revision ID: 0159
Revises: 0158
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0159"
down_revision: str | Sequence[str] | None = "0158"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_profiles",
        sa.Column("resubmitted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dropshipper_profiles", "resubmitted_at")
