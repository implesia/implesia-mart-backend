"""Add contact_email and nid_number_normalized to dropshipper_profiles (B-02, B-03).

Additive only. Stores optional business contact email without mutating users.email,
and normalized 10/13/17-digit NID numbers for non-blocking duplicate detection.

Revision ID: 0150
Revises: 0149
Create Date: 2026-12-09
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0150"
down_revision: str | None = "0149"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX_NAME = "ix_dropshipper_profiles_nid_number_normalized"
_VALID_NID_LENGTHS = (10, 13, 17)
_NON_DIGIT_RE = re.compile(r"\D+")


def _normalize_nid(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    digits = _NON_DIGIT_RE.sub("", raw)
    if len(digits) in _VALID_NID_LENGTHS:
        return digits
    return None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    inspector = sa.inspect(bind)
    existing_cols = {col["name"] for col in inspector.get_columns("dropshipper_profiles")}

    if "contact_email" not in existing_cols:
        op.add_column(
            "dropshipper_profiles",
            sa.Column("contact_email", sa.String(length=255), nullable=True),
        )
    if "nid_number_normalized" not in existing_cols:
        op.add_column(
            "dropshipper_profiles",
            sa.Column("nid_number_normalized", sa.String(length=20), nullable=True),
        )

    # Idempotent batched backfill of nid_number_normalized (never mutates nid_number).
    rows = bind.execute(
        sa.text(
            "SELECT id, nid_number FROM dropshipper_profiles "
            "WHERE nid_number_normalized IS NULL AND nid_number IS NOT NULL AND nid_number <> ''"
        )
    ).fetchall()
    for row in rows:
        norm = _normalize_nid(row[1])
        if norm is not None:
            bind.execute(
                sa.text(
                    "UPDATE dropshipper_profiles SET nid_number_normalized = :norm WHERE id = :id"
                ),
                {"norm": norm, "id": row[0]},
            )

    if dialect == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX_NAME} "
                "ON dropshipper_profiles (nid_number_normalized)"
            )
    else:
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("dropshipper_profiles")}
        if _INDEX_NAME not in existing_indexes:
            op.create_index(_INDEX_NAME, "dropshipper_profiles", ["nid_number_normalized"])


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    inspector = sa.inspect(bind)
    existing_cols = {col["name"] for col in inspector.get_columns("dropshipper_profiles")}

    if dialect == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX_NAME}")
    else:
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("dropshipper_profiles")}
        if _INDEX_NAME in existing_indexes:
            op.drop_index(_INDEX_NAME, table_name="dropshipper_profiles")

    if "nid_number_normalized" in existing_cols:
        op.drop_column("dropshipper_profiles", "nid_number_normalized")
    if "contact_email" in existing_cols:
        op.drop_column("dropshipper_profiles", "contact_email")
