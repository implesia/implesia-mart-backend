"""Backfill pre-existing duplicate active dropshipper subscription periods as superseded.

Revision ID: 0172
Revises: 0171
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0172"
down_revision: str | None = "0171"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL_SUPERSEDED_SQL = """
WITH ranked AS (
    SELECT
        id,
        ROW_NUMBER() OVER (
            PARTITION BY dropshipper_id
            ORDER BY period_start DESC, created_at DESC, id DESC
        ) AS rn
    FROM dropshipper_subscription_periods
    WHERE status = 'active'
)
UPDATE dropshipper_subscription_periods
SET status = 'superseded'
WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
"""


def upgrade() -> None:
    """Idempotently mark older active periods as superseded when a newer active period exists."""
    op.execute(sa.text(BACKFILL_SUPERSEDED_SQL))


def downgrade() -> None:
    """Data-only idempotent cleanup; no schema changes to revert."""
    pass
