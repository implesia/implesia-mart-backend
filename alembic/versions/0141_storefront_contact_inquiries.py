"""Additive migration for Phase 12: storefront_contact_inquiries table.

Revision ID: 0141
Revises: 0140
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0141"
down_revision = "0140"
branch_labels = None
depends_on = None


def _uuid_type() -> sa.types.TypeEngine[object]:
    return sa.Uuid(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "storefront_contact_inquiries",
        sa.Column("id", _uuid_type(), primary_key=True, nullable=False),
        sa.Column(
            "store_id",
            _uuid_type(),
            sa.ForeignKey("dropshipper_stores.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dropshipper_id",
            _uuid_type(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sender_name", sa.String(length=120), nullable=False),
        sa.Column("sender_phone", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("sender_email", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("message", sa.String(length=1500), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()),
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
    )
    op.create_index(
        "ix_storefront_contact_inquiries_store_id",
        "storefront_contact_inquiries",
        ["store_id"],
    )
    op.create_index(
        "ix_storefront_contact_inquiries_dropshipper_id",
        "storefront_contact_inquiries",
        ["dropshipper_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_storefront_contact_inquiries_dropshipper_id",
        table_name="storefront_contact_inquiries",
    )
    op.drop_index(
        "ix_storefront_contact_inquiries_store_id",
        table_name="storefront_contact_inquiries",
    )
    op.drop_table("storefront_contact_inquiries")
