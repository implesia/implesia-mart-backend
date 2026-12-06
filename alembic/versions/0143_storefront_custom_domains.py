"""Additive migration for Phase 14: storefront_custom_domains table.

Revision ID: 0143
Revises: 0142
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0143"
down_revision = "0142"
branch_labels = None
depends_on = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "storefront_custom_domains",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("store_id", sa.Uuid(), nullable=False),
        sa.Column("hostname", sa.String(length=253), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default="pending_dns",
        ),
        sa.Column("provider_hostname_id", sa.String(length=128), nullable=True),
        sa.Column(
            "ssl_status",
            sa.String(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("validation_records", _json_type(), nullable=False),
        sa.Column(
            "is_primary",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "is_apex",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["store_id"],
            ["dropshipper_stores.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hostname", name="uq_storefront_custom_domains_hostname"),
    )
    op.create_index(
        "ix_storefront_custom_domains_store_id",
        "storefront_custom_domains",
        ["store_id"],
    )
    op.create_index(
        "ix_storefront_custom_domains_status",
        "storefront_custom_domains",
        ["status"],
    )
    op.create_index(
        "ix_storefront_custom_domains_hostname",
        "storefront_custom_domains",
        ["hostname"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_storefront_custom_domains_hostname",
        table_name="storefront_custom_domains",
    )
    op.drop_index(
        "ix_storefront_custom_domains_status",
        table_name="storefront_custom_domains",
    )
    op.drop_index(
        "ix_storefront_custom_domains_store_id",
        table_name="storefront_custom_domains",
    )
    op.drop_table("storefront_custom_domains")
