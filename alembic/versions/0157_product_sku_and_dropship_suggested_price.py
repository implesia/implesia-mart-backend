"""Add nullable sku, dropship_suggested_price, and dropship_notes on products.

Additive only. Existing product rows stay NULL for all three columns.
Adds a case-insensitive unique partial index on products.sku when non-empty
and a non-negative check constraint on dropship_suggested_price.

Revision ID: 0157
Revises: 0156
Create Date: 2026-12-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0157"
down_revision: str | None = "0156"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SKU_INDEX = "uq_products_sku_lower"
_SUGGESTED_CHECK = "ck_products_dropship_suggested_price_non_negative"


def _column_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {col["name"] for col in inspector.get_columns("products")}


def _index_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {idx["name"] for idx in inspector.get_indexes("products") if idx.get("name")}


def _check_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {
        chk["name"] for chk in inspector.get_check_constraints("products") if chk.get("name")
    }


def upgrade() -> None:
    bind = op.get_bind()
    cols = _column_names()
    is_sqlite = bind.dialect.name == "sqlite"

    if is_sqlite:
        with op.batch_alter_table("products") as batch_op:
            if "sku" not in cols:
                batch_op.add_column(sa.Column("sku", sa.String(length=64), nullable=True))
            if "dropship_suggested_price" not in cols:
                batch_op.add_column(
                    sa.Column("dropship_suggested_price", sa.Integer(), nullable=True)
                )
            if "dropship_notes" not in cols:
                batch_op.add_column(
                    sa.Column("dropship_notes", sa.String(length=500), nullable=True)
                )
    else:
        if "sku" not in cols:
            op.add_column("products", sa.Column("sku", sa.String(length=64), nullable=True))
        if "dropship_suggested_price" not in cols:
            op.add_column(
                "products",
                sa.Column("dropship_suggested_price", sa.Integer(), nullable=True),
            )
        if "dropship_notes" not in cols:
            op.add_column(
                "products",
                sa.Column("dropship_notes", sa.String(length=500), nullable=True),
            )
        if _SUGGESTED_CHECK not in _check_names():
            op.create_check_constraint(
                _SUGGESTED_CHECK,
                "products",
                "dropship_suggested_price IS NULL OR dropship_suggested_price >= 0",
            )

    op.execute(
        sa.text(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {_SKU_INDEX} "
            "ON products (lower(sku)) WHERE sku IS NOT NULL AND sku <> ''"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    op.execute(sa.text(f"DROP INDEX IF EXISTS {_SKU_INDEX}"))

    cols = _column_names()
    if is_sqlite:
        with op.batch_alter_table("products") as batch_op:
            if "dropship_notes" in cols:
                batch_op.drop_column("dropship_notes")
            if "dropship_suggested_price" in cols:
                batch_op.drop_column("dropship_suggested_price")
            if "sku" in cols:
                batch_op.drop_column("sku")
        return

    if _SUGGESTED_CHECK in _check_names():
        op.drop_constraint(_SUGGESTED_CHECK, "products", type_="check")
    if "dropship_notes" in cols:
        op.drop_column("products", "dropship_notes")
    if "dropship_suggested_price" in cols:
        op.drop_column("products", "dropship_suggested_price")
    if "sku" in cols:
        op.drop_column("products", "sku")
