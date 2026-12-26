"""Add dropshipper_funnels and storefront_newsletter_subscribers tables.

Revision ID: 0169
Revises: 0168
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0169"
down_revision = "0168"
branch_labels = None
depends_on = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "dropshipper_funnels",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "store_id",
            sa.Uuid(),
            sa.ForeignKey("dropshipper_stores.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dropshipper_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("product_id", sa.Uuid(), nullable=True),
        sa.Column(
            "product_source_type",
            sa.String(length=16),
            nullable=False,
            server_default="implesia",
        ),
        sa.Column("config_json", _json_type(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("store_id", "slug", name="uq_dropshipper_funnels_store_slug"),
    )
    op.create_index("ix_dropshipper_funnels_store_id", "dropshipper_funnels", ["store_id"])
    op.create_index(
        "ix_dropshipper_funnels_dropshipper_id", "dropshipper_funnels", ["dropshipper_id"]
    )
    op.create_index("ix_dropshipper_funnels_status", "dropshipper_funnels", ["status"])

    op.create_table(
        "storefront_newsletter_subscribers",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "store_id",
            sa.Uuid(),
            sa.ForeignKey("dropshipper_stores.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dropshipper_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("source_page", sa.String(length=120), nullable=False, server_default="/"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_storefront_newsletter_store_id",
        "storefront_newsletter_subscribers",
        ["store_id"],
    )
    op.create_index(
        "ix_storefront_newsletter_dropshipper_id",
        "storefront_newsletter_subscribers",
        ["dropshipper_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_storefront_newsletter_dropshipper_id", table_name="storefront_newsletter_subscribers"
    )
    op.drop_index(
        "ix_storefront_newsletter_store_id", table_name="storefront_newsletter_subscribers"
    )
    op.drop_table("storefront_newsletter_subscribers")

    op.drop_index("ix_dropshipper_funnels_status", table_name="dropshipper_funnels")
    op.drop_index("ix_dropshipper_funnels_dropshipper_id", table_name="dropshipper_funnels")
    op.drop_index("ix_dropshipper_funnels_store_id", table_name="dropshipper_funnels")
    op.drop_table("dropshipper_funnels")
