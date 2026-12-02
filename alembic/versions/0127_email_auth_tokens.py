"""Add users.email_verified_at and user_auth_tokens table for email reset/verification.

Revision ID: 0127
Revises: 0126
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0127"
down_revision: str | None = "0126"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "user_auth_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("target_email", sa.String(length=320), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_ip", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_user_auth_tokens_user_id", "user_auth_tokens", ["user_id"])
    op.create_index("ix_user_auth_tokens_purpose", "user_auth_tokens", ["purpose"])
    op.create_index("ix_user_auth_tokens_token_hash", "user_auth_tokens", ["token_hash"])
    op.create_index("ix_user_auth_tokens_expires_at", "user_auth_tokens", ["expires_at"])
    op.create_index(
        "ix_user_auth_tokens_user_purpose",
        "user_auth_tokens",
        ["user_id", "purpose"],
    )


def downgrade() -> None:
    op.drop_index("ix_user_auth_tokens_user_purpose", table_name="user_auth_tokens")
    op.drop_index("ix_user_auth_tokens_expires_at", table_name="user_auth_tokens")
    op.drop_index("ix_user_auth_tokens_token_hash", table_name="user_auth_tokens")
    op.drop_index("ix_user_auth_tokens_purpose", table_name="user_auth_tokens")
    op.drop_index("ix_user_auth_tokens_user_id", table_name="user_auth_tokens")
    op.drop_table("user_auth_tokens")
    op.drop_column("users", "email_verified_at")
