"""Index store_versions.created_by.

Additive. Migration 0139 added the foreign key without an index. The version
pointers on dropshipper_stores were already indexed there.

Revision ID: 0147
Revises: 0146
Create Date: 2026-12-06
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0147"
down_revision: str | None = "0146"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        op.f("ix_store_versions_created_by"),
        "store_versions",
        ["created_by"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_store_versions_created_by"), table_name="store_versions")
