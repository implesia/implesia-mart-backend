"""Index new foreign keys and set the Starter plan template cap.

Additive indexes only. Existing Starter rows whose ``max_templates`` is still
NULL (migration 0130 added the column without a backfill) are set to 1, the
documented free-plan cap. Paid plans stay NULL, which means unlimited.
No rows are deleted and no column is dropped or narrowed.

Revision ID: 0138
Revises: 0137
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0138"
down_revision: str | None = "0137"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXES: tuple[tuple[str, str], ...] = (
    ("dropshipper_admin_notes", "author_id"),
    ("dropship_catalog_import_batches", "actor_id"),
    ("dropship_catalog_import_batches", "undone_by"),
    ("dropship_catalog_change_batches", "actor_id"),
    ("dropship_catalog_change_batches", "undone_by"),
    ("dropshipper_payout_account_change_requests", "profile_id"),
    ("dropshipper_payout_account_change_requests", "processed_by"),
    ("customer_return_requests", "reviewed_by"),
)


def upgrade() -> None:
    for table, column in _INDEXES:
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column], unique=False)
    op.execute(
        sa.text(
            "UPDATE dropshipper_plans SET max_templates = 1 "
            "WHERE slug = 'starter' AND max_templates IS NULL"
        )
    )


def downgrade() -> None:
    for table, column in reversed(_INDEXES):
        op.drop_index(op.f(f"ix_{table}_{column}"), table_name=table)
