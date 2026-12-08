"""Add trx_id_normalized & idempotency_key columns + partial unique indexes (A-02).

Additive only. Never deletes or modifies existing transaction_id values.
Existing non-rejected duplicate (payment_method, normalized trx_id) rows are
left with trx_id_normalized = NULL so the partial unique indexes never fail
and those rows remain intact and flagged in admin review lists.

Revision ID: 0148
Revises: 0147
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0148"
down_revision: str | None = "0147"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BATCH_SIZE = 500


def _normalize_trx(raw: str | None) -> str | None:
    if not raw:
        return None
    norm = "".join(raw.strip().split()).upper()
    return norm or None


def _backfill_trx_normalized(conn: sa.Connection) -> None:
    """Idempotently backfill trx_id_normalized in batches, excluding any duplicates."""
    counts: Counter[tuple[str, str]] = Counter()
    for table in ("dropshipper_topup_requests", "dropshipper_plan_payment_requests"):
        rows = conn.execute(
            sa.text(
                f"SELECT payment_method, transaction_id FROM {table} WHERE status <> 'rejected'"
            )
        ).fetchall()
        for method, trx in rows:
            norm = _normalize_trx(trx)
            if norm:
                counts[(str(method or "").strip().lower(), norm)] += 1

    duplicate_keys = {k for k, v in counts.items() if v > 1}

    for table in ("dropshipper_topup_requests", "dropshipper_plan_payment_requests"):
        last_id: object | None = None
        while True:
            if last_id is None:
                batch = conn.execute(
                    sa.text(
                        f"SELECT id, payment_method, transaction_id, status "
                        f"FROM {table} "
                        f"WHERE trx_id_normalized IS NULL "
                        f"ORDER BY id LIMIT :lim"
                    ),
                    {"lim": _BATCH_SIZE},
                ).fetchall()
            else:
                batch = conn.execute(
                    sa.text(
                        f"SELECT id, payment_method, transaction_id, status "
                        f"FROM {table} "
                        f"WHERE trx_id_normalized IS NULL AND id > :last_id "
                        f"ORDER BY id LIMIT :lim"
                    ),
                    {"last_id": last_id, "lim": _BATCH_SIZE},
                ).fetchall()
            if not batch:
                break

            last_id = batch[-1][0]
            for row_id, method, trx, status in batch:
                norm = _normalize_trx(trx)
                if not norm:
                    continue
                key = (str(method or "").strip().lower(), norm)
                # Leave pre-existing non-rejected duplicates as NULL (never delete/modify).
                if status != "rejected" and key in duplicate_keys:
                    continue
                conn.execute(
                    sa.text(f"UPDATE {table} SET trx_id_normalized = :norm WHERE id = :row_id"),
                    {"row_id": row_id, "norm": norm},
                )


def _ensure_valid_unique_index_pg(conn: sa.Connection, index_name: str, create_sql: str) -> None:
    """Drop an invalid index (pg_index.indisvalid=false) concurrently before recreating it."""
    is_invalid = conn.execute(
        sa.text(
            "SELECT EXISTS ("
            "  SELECT 1 FROM pg_class c "
            "  JOIN pg_index i ON i.indexrelid = c.oid "
            "  WHERE c.relname = :idx AND NOT i.indisvalid"
            ")"
        ),
        {"idx": index_name},
    ).scalar()
    if is_invalid:
        op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}"))
    op.execute(sa.text(create_sql))


def upgrade() -> None:
    op.add_column(
        "dropshipper_topup_requests",
        sa.Column("trx_id_normalized", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "dropshipper_topup_requests",
        sa.Column("idempotency_key", sa.String(length=160), nullable=True),
    )
    op.add_column(
        "dropshipper_plan_payment_requests",
        sa.Column("trx_id_normalized", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "dropshipper_plan_payment_requests",
        sa.Column("idempotency_key", sa.String(length=160), nullable=True),
    )

    conn = op.get_bind()
    _backfill_trx_normalized(conn)

    is_pg = conn.dialect.name == "postgresql"
    if is_pg:
        with op.get_context().autocommit_block():
            _ensure_valid_unique_index_pg(
                conn,
                "uq_dropshipper_topup_requests_method_trx_active",
                "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS "
                "uq_dropshipper_topup_requests_method_trx_active "
                "ON dropshipper_topup_requests (LOWER(payment_method), trx_id_normalized) "
                "WHERE status <> 'rejected' AND trx_id_normalized IS NOT NULL",
            )
            _ensure_valid_unique_index_pg(
                conn,
                "uq_dropshipper_plan_payment_requests_method_trx_active",
                "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS "
                "uq_dropshipper_plan_payment_requests_method_trx_active "
                "ON dropshipper_plan_payment_requests "
                "(LOWER(payment_method), trx_id_normalized) "
                "WHERE status <> 'rejected' AND trx_id_normalized IS NOT NULL",
            )
            _ensure_valid_unique_index_pg(
                conn,
                "uq_dropshipper_topup_requests_idem_key",
                "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS "
                "uq_dropshipper_topup_requests_idem_key "
                "ON dropshipper_topup_requests (dropshipper_id, idempotency_key) "
                "WHERE idempotency_key IS NOT NULL",
            )
            _ensure_valid_unique_index_pg(
                conn,
                "uq_dropshipper_plan_payment_requests_idem_key",
                "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS "
                "uq_dropshipper_plan_payment_requests_idem_key "
                "ON dropshipper_plan_payment_requests (dropshipper_id, idempotency_key) "
                "WHERE idempotency_key IS NOT NULL",
            )
    else:
        op.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_dropshipper_topup_requests_method_trx_active "
                "ON dropshipper_topup_requests (LOWER(payment_method), trx_id_normalized) "
                "WHERE status <> 'rejected' AND trx_id_normalized IS NOT NULL"
            )
        )
        op.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_dropshipper_plan_payment_requests_method_trx_active "
                "ON dropshipper_plan_payment_requests (LOWER(payment_method), trx_id_normalized) "
                "WHERE status <> 'rejected' AND trx_id_normalized IS NOT NULL"
            )
        )
        op.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_dropshipper_topup_requests_idem_key "
                "ON dropshipper_topup_requests (dropshipper_id, idempotency_key) "
                "WHERE idempotency_key IS NOT NULL"
            )
        )
        op.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_dropshipper_plan_payment_requests_idem_key "
                "ON dropshipper_plan_payment_requests (dropshipper_id, idempotency_key) "
                "WHERE idempotency_key IS NOT NULL"
            )
        )


def downgrade() -> None:
    conn = op.get_bind()
    is_pg = conn.dialect.name == "postgresql"
    indexes = (
        "uq_dropshipper_plan_payment_requests_idem_key",
        "uq_dropshipper_topup_requests_idem_key",
        "uq_dropshipper_plan_payment_requests_method_trx_active",
        "uq_dropshipper_topup_requests_method_trx_active",
    )
    if is_pg:
        with op.get_context().autocommit_block():
            for idx in indexes:
                op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {idx}"))
    else:
        for idx in indexes:
            op.execute(sa.text(f"DROP INDEX IF EXISTS {idx}"))

    op.drop_column("dropshipper_plan_payment_requests", "idempotency_key")
    op.drop_column("dropshipper_plan_payment_requests", "trx_id_normalized")
    op.drop_column("dropshipper_topup_requests", "idempotency_key")
    op.drop_column("dropshipper_topup_requests", "trx_id_normalized")
