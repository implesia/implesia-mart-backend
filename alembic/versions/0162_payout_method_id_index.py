"""Index dropshipper_payout_requests.payout_method_id.

Additive index only. Existing payout rows are left unchanged. The foreign
key was added in 0158 without a leading index.

Revision ID: 0162
Revises: 0161
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0162"
down_revision: str | None = "0161"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_dropshipper_payout_requests_payout_method_id"
_TABLE = "dropshipper_payout_requests"
_COLUMN = "payout_method_id"


def _index_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {idx["name"] for idx in inspector.get_indexes(_TABLE) if idx.get("name")}


def upgrade() -> None:
    if _INDEX in _index_names():
        return
    op.create_index(op.f(_INDEX), _TABLE, [_COLUMN], unique=False)


def downgrade() -> None:
    if _INDEX not in _index_names():
        return
    op.drop_index(op.f(_INDEX), table_name=_TABLE)
