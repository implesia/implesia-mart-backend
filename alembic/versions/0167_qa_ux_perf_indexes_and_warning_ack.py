"""Add composite order/incomplete-order filter indexes and nullable warning acknowledged_at.

Revision ID: 0167
Revises: 0166
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0167"
down_revision: str | None = "0166"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IDX_ORDERS_DS_STATUS_CREATED = "ix_orders_dropshipper_status_created"
_IDX_INCOMPLETE_DS_STATUS_UPDATED = "ix_ds_incomplete_orders_ds_status_updated"


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    warning_cols = {c["name"] for c in inspector.get_columns("dropshipper_warnings")}
    if "acknowledged_at" not in warning_cols:
        op.add_column(
            "dropshipper_warnings",
            sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        )

    if _is_postgres():
        with op.get_context().autocommit_block():
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_IDX_ORDERS_DS_STATUS_CREATED} "
                "ON orders (dropshipper_id, status, created_at DESC)"
            )
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_IDX_INCOMPLETE_DS_STATUS_UPDATED} "
                "ON dropshipper_incomplete_orders (dropshipper_id, status, updated_at DESC)"
            )
    else:
        existing_order_idxs = {i["name"] for i in inspector.get_indexes("orders")}
        if _IDX_ORDERS_DS_STATUS_CREATED not in existing_order_idxs:
            op.create_index(
                _IDX_ORDERS_DS_STATUS_CREATED,
                "orders",
                ["dropshipper_id", "status", "created_at"],
            )
        existing_inc_idxs = {
            i["name"] for i in inspector.get_indexes("dropshipper_incomplete_orders")
        }
        if _IDX_INCOMPLETE_DS_STATUS_UPDATED not in existing_inc_idxs:
            op.create_index(
                _IDX_INCOMPLETE_DS_STATUS_UPDATED,
                "dropshipper_incomplete_orders",
                ["dropshipper_id", "status", "updated_at"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _is_postgres():
        with op.get_context().autocommit_block():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_IDX_INCOMPLETE_DS_STATUS_UPDATED}")
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_IDX_ORDERS_DS_STATUS_CREATED}")
    else:
        existing_inc_idxs = {
            i["name"] for i in inspector.get_indexes("dropshipper_incomplete_orders")
        }
        if _IDX_INCOMPLETE_DS_STATUS_UPDATED in existing_inc_idxs:
            op.drop_index(
                _IDX_INCOMPLETE_DS_STATUS_UPDATED,
                table_name="dropshipper_incomplete_orders",
            )
        existing_order_idxs = {i["name"] for i in inspector.get_indexes("orders")}
        if _IDX_ORDERS_DS_STATUS_CREATED in existing_order_idxs:
            op.drop_index(_IDX_ORDERS_DS_STATUS_CREATED, table_name="orders")

    warning_cols = {c["name"] for c in inspector.get_columns("dropshipper_warnings")}
    if "acknowledged_at" in warning_cols:
        op.drop_column("dropshipper_warnings", "acknowledged_at")
