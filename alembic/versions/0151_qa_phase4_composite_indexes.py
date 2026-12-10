"""QA Phase 4 (B-09): composite hot-path indexes for orders and incomplete_orders.

Revision ID: 0151
Revises: 0150
Create Date: 2026-12-09

Additive, index-only migration. Uses CREATE/DROP INDEX CONCURRENTLY inside an
autocommit block on PostgreSQL so live reads and writes are never blocked.
Sets session-level statement_timeout = 0 and lock_timeout = '10s' on the
one-off autocommit connection; if the lock timeout hits, the migration fails
cleanly and can be rerun safely (invalid partial indexes are dropped first and
creation uses IF NOT EXISTS).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0151"
down_revision: str | None = "0150"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None

_INDEX_SPECS: tuple[tuple[str, str], ...] = (
    (
        "ix_orders_dropshipper_id_created_at_desc",
        "orders (dropshipper_id, created_at DESC)",
    ),
    (
        "ix_orders_dropshipper_id_origin_created_at",
        "orders (dropshipper_id, origin, created_at)",
    ),
    (
        "ix_dropshipper_incomplete_orders_store_id_phone",
        "dropshipper_incomplete_orders (store_id, phone)",
    ),
)


def _drop_invalid_pg_index(name: str) -> None:
    """Drop an INVALID concurrent index left by an aborted earlier build before recreating."""
    bind = op.get_bind()
    is_invalid = bind.execute(
        sa.text(
            "SELECT 1 FROM pg_class c "
            "JOIN pg_index i ON i.indexrelid = c.oid "
            "WHERE c.relname = :name AND NOT i.indisvalid"
        ),
        {"name": name},
    ).scalar()
    if is_invalid:
        op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(sa.text("SET statement_timeout = 0"))
            op.execute(sa.text("SET lock_timeout = '10s'"))
            for name, target in _INDEX_SPECS:
                _drop_invalid_pg_index(name)
                op.execute(sa.text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {target}"))
    else:
        for name, target in _INDEX_SPECS:
            op.execute(sa.text(f"CREATE INDEX IF NOT EXISTS {name} ON {target}"))


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        with op.get_context().autocommit_block():
            for name, _ in reversed(_INDEX_SPECS):
                op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
    else:
        for name, _ in reversed(_INDEX_SPECS):
            op.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))
