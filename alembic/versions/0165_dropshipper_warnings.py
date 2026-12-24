"""Add dropshipper warning_count, last_warning_at, and dropshipper_warnings audit table.

Revision ID: 0165
Revises: 0164
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0165"
down_revision: str | None = "0164"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(col["name"] == column for col in sa.inspect(op.get_bind()).get_columns(table))


def _has_index(table: str, index_name: str) -> bool:
    return any(idx["name"] == index_name for idx in sa.inspect(op.get_bind()).get_indexes(table))


def upgrade() -> None:
    if _has_table("dropshipper_profiles"):
        if not _has_column("dropshipper_profiles", "warning_count"):
            op.add_column(
                "dropshipper_profiles",
                sa.Column("warning_count", sa.Integer(), nullable=False, server_default="0"),
            )
        if not _has_column("dropshipper_profiles", "last_warning_at"):
            op.add_column(
                "dropshipper_profiles",
                sa.Column("last_warning_at", sa.DateTime(timezone=True), nullable=True),
            )

    if not _has_table("dropshipper_warnings"):
        op.create_table(
            "dropshipper_warnings",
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
            sa.Column("severity", sa.String(length=24), nullable=False, server_default="warning"),
            sa.Column("reason_code", sa.String(length=48), nullable=False, server_default="custom"),
            sa.Column("title", sa.String(length=180), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("email_sent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column(
                "created_by",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.CheckConstraint(
                "severity IN ('warning', 'final_warning', 'hold_notice')",
                name="ck_ds_warnings_severity_known",
            ),
        )
        op.create_index(
            "ix_dropshipper_warnings_profile_id", "dropshipper_warnings", ["profile_id"]
        )
        op.create_index(
            "ix_dropshipper_warnings_dropshipper_id", "dropshipper_warnings", ["dropshipper_id"]
        )
        op.create_index(
            "ix_dropshipper_warnings_created_by", "dropshipper_warnings", ["created_by"]
        )
        op.create_index(
            "ix_dropshipper_warnings_profile_created",
            "dropshipper_warnings",
            ["profile_id", "created_at"],
        )


def downgrade() -> None:
    if _has_table("dropshipper_warnings"):
        for idx in (
            "ix_dropshipper_warnings_profile_created",
            "ix_dropshipper_warnings_created_by",
            "ix_dropshipper_warnings_dropshipper_id",
            "ix_dropshipper_warnings_profile_id",
        ):
            if _has_index("dropshipper_warnings", idx):
                op.drop_index(idx, table_name="dropshipper_warnings")
        op.drop_table("dropshipper_warnings")

    if _has_table("dropshipper_profiles"):
        with op.batch_alter_table("dropshipper_profiles") as batch_op:
            if _has_column("dropshipper_profiles", "last_warning_at"):
                batch_op.drop_column("last_warning_at")
            if _has_column("dropshipper_profiles", "warning_count"):
                batch_op.drop_column("warning_count")
