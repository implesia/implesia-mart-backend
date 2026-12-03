"""Add onboarding checklist fields, help video URL, and payout account change requests.

Revision ID: 0133
Revises: 0132
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0133"
down_revision: str | None = "0132"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipping_settings",
        sa.Column("onboarding_help_video_url", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("onboarding_dismissed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("onboarding_store_shared_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "dropshipper_payout_account_change_requests",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "dropshipper_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.Uuid(),
            sa.ForeignKey("dropshipper_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payout_method", sa.String(length=24), nullable=False),
        sa.Column("payout_account_number", sa.String(length=64), nullable=False),
        sa.Column("payout_account_name", sa.String(length=120), nullable=False),
        sa.Column("bank_name", sa.String(length=120), nullable=True),
        sa.Column("bank_branch", sa.String(length=120), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("admin_note", sa.String(length=500), nullable=False, server_default=""),
        sa.Column(
            "processed_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_ds_payout_change_status_known",
        ),
    )
    op.create_index(
        "ix_ds_payout_change_dropshipper",
        "dropshipper_payout_account_change_requests",
        ["dropshipper_id"],
    )
    op.create_index(
        "ix_ds_payout_change_status",
        "dropshipper_payout_account_change_requests",
        ["status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ds_payout_change_status", table_name="dropshipper_payout_account_change_requests"
    )
    op.drop_index(
        "ix_ds_payout_change_dropshipper", table_name="dropshipper_payout_account_change_requests"
    )
    op.drop_table("dropshipper_payout_account_change_requests")
    op.drop_column("dropshipper_profiles", "onboarding_store_shared_at")
    op.drop_column("dropshipper_profiles", "onboarding_dismissed_at")
    op.drop_column("dropshipping_settings", "onboarding_help_video_url")
