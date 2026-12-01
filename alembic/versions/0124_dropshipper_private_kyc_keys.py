"""Add private KYC storage key columns on dropshipper_profiles.

Revision ID: 0124
Revises: 0123
Create Date: 2026-12-01

Additive only: adds nullable ``nid_front_key`` and ``nid_back_key`` columns to
``dropshipper_profiles``. Legacy ``nid_front_url`` and ``nid_back_url`` columns
remain untouched so existing data is preserved until migrated and approved.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0124"
down_revision: str | None = "0123"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_profiles",
        sa.Column("nid_front_key", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("nid_back_key", sa.String(length=500), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dropshipper_profiles", "nid_back_key")
    op.drop_column("dropshipper_profiles", "nid_front_key")
