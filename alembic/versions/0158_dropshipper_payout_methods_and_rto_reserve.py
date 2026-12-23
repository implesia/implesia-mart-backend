"""Add dropshipper_payout_methods table and hybrid RTO safety reserve columns.

Additive only.
- Creates ``dropshipper_payout_methods`` for multiple saved payout methods.
- Adds ``dropship_rto_reserve_amount`` (default 500) on ``dropshipping_settings``.
- Adds nullable ``rto_reserve_override`` on ``dropshipper_profiles`` for Trusted Sellers.
- Adds nullable ``payout_method_id`` and ``routing_number`` on ``dropshipper_payout_requests``.

Revision ID: 0158
Revises: 0157
Create Date: 2026-12-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0158"
down_revision: str | None = "0157"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_PAYOUT_METHODS = "dropshipper_payout_methods"
_RESERVE_CHECK = "ck_dropshipping_settings_dropship_rto_reserve_non_negative"
_OVERRIDE_CHECK = "ck_dropshipper_profiles_rto_reserve_override_non_negative"


def _table_names() -> set[str]:
    bind = op.get_bind()
    return set(sa.inspect(bind).get_table_names())


def _column_names(table: str) -> set[str]:
    bind = op.get_bind()
    return {col["name"] for col in sa.inspect(bind).get_columns(table)}


def _check_names(table: str) -> set[str]:
    bind = op.get_bind()
    return {
        chk["name"]
        for chk in sa.inspect(bind).get_check_constraints(table)
        if chk.get("name")
    }


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    tables = _table_names()

    if _TABLE_PAYOUT_METHODS not in tables:
        op.create_table(
            _TABLE_PAYOUT_METHODS,
            sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
            sa.Column(
                "dropshipper_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("method", sa.String(length=24), nullable=False),
            sa.Column(
                "account_name",
                sa.String(length=160),
                nullable=False,
                server_default="",
            ),
            sa.Column("account_number", sa.String(length=64), nullable=False),
            sa.Column("bank_name", sa.String(length=120), nullable=True),
            sa.Column("branch_name", sa.String(length=120), nullable=True),
            sa.Column("routing_number", sa.String(length=64), nullable=True),
            sa.Column(
                "is_default",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            sa.Column(
                "is_verified",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.CheckConstraint(
                "method IN ('bkash', 'nagad', 'rocket', 'bank')",
                name="ck_ds_payout_methods_method_known",
            ),
        )
        op.create_index(
            "ix_ds_payout_methods_dropshipper_id",
            _TABLE_PAYOUT_METHODS,
            ["dropshipper_id"],
        )

    settings_cols = _column_names("dropshipping_settings")
    if "dropship_rto_reserve_amount" not in settings_cols:
        if is_sqlite:
            with op.batch_alter_table("dropshipping_settings") as batch_op:
                batch_op.add_column(
                    sa.Column(
                        "dropship_rto_reserve_amount",
                        sa.Integer(),
                        nullable=False,
                        server_default="500",
                    )
                )
        else:
            op.add_column(
                "dropshipping_settings",
                sa.Column(
                    "dropship_rto_reserve_amount",
                    sa.Integer(),
                    nullable=False,
                    server_default="500",
                ),
            )
            if _RESERVE_CHECK not in _check_names("dropshipping_settings"):
                op.create_check_constraint(
                    _RESERVE_CHECK,
                    "dropshipping_settings",
                    "dropship_rto_reserve_amount >= 0",
                )

    profile_cols = _column_names("dropshipper_profiles")
    if "rto_reserve_override" not in profile_cols:
        if is_sqlite:
            with op.batch_alter_table("dropshipper_profiles") as batch_op:
                batch_op.add_column(
                    sa.Column("rto_reserve_override", sa.Integer(), nullable=True)
                )
        else:
            op.add_column(
                "dropshipper_profiles",
                sa.Column("rto_reserve_override", sa.Integer(), nullable=True),
            )
            if _OVERRIDE_CHECK not in _check_names("dropshipper_profiles"):
                op.create_check_constraint(
                    _OVERRIDE_CHECK,
                    "dropshipper_profiles",
                    "rto_reserve_override IS NULL OR rto_reserve_override >= 0",
                )

    payout_cols = _column_names("dropshipper_payout_requests")
    if is_sqlite:
        with op.batch_alter_table("dropshipper_payout_requests") as batch_op:
            if "payout_method_id" not in payout_cols:
                batch_op.add_column(sa.Column("payout_method_id", sa.Uuid(), nullable=True))
            if "routing_number" not in payout_cols:
                batch_op.add_column(
                    sa.Column("routing_number", sa.String(length=64), nullable=True)
                )
    else:
        if "payout_method_id" not in payout_cols:
            op.add_column(
                "dropshipper_payout_requests",
                sa.Column(
                    "payout_method_id",
                    sa.Uuid(),
                    sa.ForeignKey(f"{_TABLE_PAYOUT_METHODS}.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
        if "routing_number" not in payout_cols:
            op.add_column(
                "dropshipper_payout_requests",
                sa.Column("routing_number", sa.String(length=64), nullable=True),
            )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    payout_cols = _column_names("dropshipper_payout_requests")
    if is_sqlite:
        with op.batch_alter_table("dropshipper_payout_requests") as batch_op:
            if "routing_number" in payout_cols:
                batch_op.drop_column("routing_number")
            if "payout_method_id" in payout_cols:
                batch_op.drop_column("payout_method_id")
    else:
        if "routing_number" in payout_cols:
            op.drop_column("dropshipper_payout_requests", "routing_number")
        if "payout_method_id" in payout_cols:
            op.drop_column("dropshipper_payout_requests", "payout_method_id")

    profile_cols = _column_names("dropshipper_profiles")
    if "rto_reserve_override" in profile_cols:
        if is_sqlite:
            with op.batch_alter_table("dropshipper_profiles") as batch_op:
                batch_op.drop_column("rto_reserve_override")
        else:
            if _OVERRIDE_CHECK in _check_names("dropshipper_profiles"):
                op.drop_constraint(_OVERRIDE_CHECK, "dropshipper_profiles", type_="check")
            op.drop_column("dropshipper_profiles", "rto_reserve_override")

    settings_cols = _column_names("dropshipping_settings")
    if "dropship_rto_reserve_amount" in settings_cols:
        if is_sqlite:
            with op.batch_alter_table("dropshipping_settings") as batch_op:
                batch_op.drop_column("dropship_rto_reserve_amount")
        else:
            if _RESERVE_CHECK in _check_names("dropshipping_settings"):
                op.drop_constraint(_RESERVE_CHECK, "dropshipping_settings", type_="check")
            op.drop_column("dropshipping_settings", "dropship_rto_reserve_amount")

    if _TABLE_PAYOUT_METHODS in _table_names():
        op.drop_index("ix_ds_payout_methods_dropshipper_id", table_name=_TABLE_PAYOUT_METHODS)
        op.drop_table(_TABLE_PAYOUT_METHODS)
