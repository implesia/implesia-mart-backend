"""Phase 10F: add optional homepage H1 BN/EN to site_settings.

Revision ID: 0161
Revises: 0160
Create Date: 2026-12-24

Additive only. Both columns are nullable. Existing rows stay null so the
storefront keeps its built-in homepage H1 until an editor saves a value.
Downgrade drops only these two columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0161"
down_revision: str | None = "0160"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "site_settings",
        sa.Column("seo_h1_bn", sa.String(length=160), nullable=True),
    )
    op.add_column(
        "site_settings",
        sa.Column("seo_h1_en", sa.String(length=160), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("site_settings", "seo_h1_en")
    op.drop_column("site_settings", "seo_h1_bn")
