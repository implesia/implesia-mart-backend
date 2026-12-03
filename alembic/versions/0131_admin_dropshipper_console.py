"""Add dropshipper_admin_notes table for the admin dropshipper management console.

`order_hold_active` (0129), `dropshipper_account_events` (0129), and
`dropshipper_subscription_periods` (0130) are already created by earlier revisions.

Revision ID: 0131
Revises: 0130
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0131"
down_revision: str | None = "0130"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "dropshipper_admin_notes",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "profile_id",
            sa.Uuid(),
            sa.ForeignKey("dropshipper_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dropshipper_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "author_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("body", sa.String(length=2000), nullable=False),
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
    )
    op.create_index(
        "ix_dropshipper_admin_notes_profile_created",
        "dropshipper_admin_notes",
        ["profile_id", "created_at"],
    )
    op.create_index(
        "ix_dropshipper_admin_notes_dropshipper_id",
        "dropshipper_admin_notes",
        ["dropshipper_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_dropshipper_admin_notes_dropshipper_id", table_name="dropshipper_admin_notes")
    op.drop_index(
        "ix_dropshipper_admin_notes_profile_created", table_name="dropshipper_admin_notes"
    )
    op.drop_table("dropshipper_admin_notes")
