"""Add dropshipper_stores.published_at and dropshipper_store_slug_redirects table.

Revision ID: 0124
Revises: 0123
Create Date: 2026-12-01

Additive-only:
* ``dropshipper_stores.published_at`` — nullable timezone-aware timestamp set when
  a partner publishes their storefront. Existing rows stay ``NULL`` (no backfill).
* ``dropshipper_store_slug_redirects`` — old storefront slugs that permanently
  redirect (HTTP 301) to the store's current slug.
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
        "dropshipper_stores",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "dropshipper_store_slug_redirects",
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("store_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["store_id"],
            ["dropshipper_stores.id"],
            name=op.f("fk_dropshipper_store_slug_redirects_store_id_dropshipper_stores"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("slug", name=op.f("pk_dropshipper_store_slug_redirects")),
    )
    op.create_index(
        op.f("ix_dropshipper_store_slug_redirects_store_id"),
        "dropshipper_store_slug_redirects",
        ["store_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_dropshipper_store_slug_redirects_store_id"),
        table_name="dropshipper_store_slug_redirects",
    )
    op.drop_table("dropshipper_store_slug_redirects")
    op.drop_column("dropshipper_stores", "published_at")
