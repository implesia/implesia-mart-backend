"""Add dropship order routing columns (auto-forward lock + single-alert claim).

Revision ID: 0126
Revises: 0125
Create Date: 2026-12-01

Additive only:
- Adds ``auto_forward_locked``, ``auto_forward_lock_reason``,
  ``auto_forward_locked_at``, and ``auto_forward_locked_by`` on
  ``dropshipper_profiles``.
- Adds nullable ``implesia_alerted_at`` and ``forwarded_source`` on ``orders``.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0126"
down_revision: str | None = "0125"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dropshipper_profiles",
        sa.Column(
            "auto_forward_locked",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("auto_forward_lock_reason", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("auto_forward_locked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "dropshipper_profiles",
        sa.Column("auto_forward_locked_by", sa.Uuid(), nullable=True),
    )
    op.create_index(
        op.f("ix_dropshipper_profiles_auto_forward_locked_by"),
        "dropshipper_profiles",
        ["auto_forward_locked_by"],
        unique=False,
    )
    # SQLite cannot ALTER TABLE ... ADD CONSTRAINT. The model still declares
    # the foreign key, and create_all (used by the test database) applies it.
    if op.get_bind().dialect.name != "sqlite":
        op.create_foreign_key(
            op.f("fk_dropshipper_profiles_auto_forward_locked_by_users"),
            "dropshipper_profiles",
            "users",
            ["auto_forward_locked_by"],
            ["id"],
            ondelete="SET NULL",
        )
    op.add_column(
        "orders",
        sa.Column("implesia_alerted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("forwarded_source", sa.String(length=16), nullable=True),
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint(
            op.f("fk_dropshipper_profiles_auto_forward_locked_by_users"),
            "dropshipper_profiles",
            type_="foreignkey",
        )
    op.drop_index(
        op.f("ix_dropshipper_profiles_auto_forward_locked_by"),
        table_name="dropshipper_profiles",
    )
    op.drop_column("orders", "forwarded_source")
    op.drop_column("orders", "implesia_alerted_at")
    op.drop_column("dropshipper_profiles", "auto_forward_locked_by")
    op.drop_column("dropshipper_profiles", "auto_forward_locked_at")
    op.drop_column("dropshipper_profiles", "auto_forward_lock_reason")
    op.drop_column("dropshipper_profiles", "auto_forward_locked")
