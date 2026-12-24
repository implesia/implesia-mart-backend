"""Add nullable homepage BN/EN H1 columns on site_settings.

Additive only. Existing rows stay NULL. Null means the storefront keeps
its built-in multi-category homepage H1. No backfill, no drops, and no
existing SEO title/description values are modified.

Revision ID: 0161
Revises: 0160
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0161"
down_revision: str | None = "0160"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _column_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {col["name"] for col in inspector.get_columns("site_settings")}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _column_names()
    missing_bn = "seo_h1_bn" not in cols
    missing_en = "seo_h1_en" not in cols
    if not missing_bn and not missing_en:
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("site_settings") as batch_op:
            if missing_bn:
                batch_op.add_column(sa.Column("seo_h1_bn", sa.String(length=160), nullable=True))
            if missing_en:
                batch_op.add_column(sa.Column("seo_h1_en", sa.String(length=160), nullable=True))
        return
    if missing_bn:
        op.add_column(
            "site_settings",
            sa.Column("seo_h1_bn", sa.String(length=160), nullable=True),
        )
    if missing_en:
        op.add_column(
            "site_settings",
            sa.Column("seo_h1_en", sa.String(length=160), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    cols = _column_names()
    drop_bn = "seo_h1_bn" in cols
    drop_en = "seo_h1_en" in cols
    if not drop_bn and not drop_en:
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("site_settings") as batch_op:
            if drop_en:
                batch_op.drop_column("seo_h1_en")
            if drop_bn:
                batch_op.drop_column("seo_h1_bn")
        return
    if drop_en:
        op.drop_column("site_settings", "seo_h1_en")
    if drop_bn:
        op.drop_column("site_settings", "seo_h1_bn")
