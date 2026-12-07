"""Widen dropshipper_wallet_transactions.entry_type check constraint for profit_clawback (A-15).

Additive only. Allows recording `profit_clawback` ledger entries when
DROPSHIP_PROFIT_CLAWBACK_ENABLED is turned on.

Revision ID: 0149
Revises: 0148
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0149"
down_revision: str | None = "0148"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT_NAME = "ck_dropshipper_wallet_transactions_entry_type_known"
_OLD_WALLET_ENTRY_CHECK = (
    "entry_type IN ('credit_pending', 'unlock_available', 'debit_rto', "
    "'debit_withdrawal_lock', 'withdrawal_paid', 'withdrawal_refund', "
    "'credit_topup', 'admin_adjustment', 'subscription_payment')"
)
_NEW_WALLET_ENTRY_CHECK = (
    "entry_type IN ('credit_pending', 'unlock_available', 'debit_rto', "
    "'debit_withdrawal_lock', 'withdrawal_paid', 'withdrawal_refund', "
    "'credit_topup', 'admin_adjustment', 'subscription_payment', 'profit_clawback')"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("dropshipper_wallet_transactions", schema=None) as batch_op:
            batch_op.drop_constraint(op.f(_CONSTRAINT_NAME), type_="check")
            batch_op.create_check_constraint(op.f(_CONSTRAINT_NAME), _NEW_WALLET_ENTRY_CHECK)
    else:
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"DROP CONSTRAINT IF EXISTS {_CONSTRAINT_NAME}"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"ADD CONSTRAINT {_CONSTRAINT_NAME} CHECK ({_NEW_WALLET_ENTRY_CHECK}) NOT VALID"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"VALIDATE CONSTRAINT {_CONSTRAINT_NAME}"
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    clawback_count = int(
        bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM dropshipper_wallet_transactions "
                "WHERE entry_type = 'profit_clawback'"
            )
        ).scalar()
        or 0
    )
    if clawback_count > 0:
        raise RuntimeError(
            f"Cannot downgrade migration 0149: {clawback_count} "
            f"dropshipper_wallet_transactions row(s) have entry_type='profit_clawback'. "
            f"Reconcile or remove those rows before downgrading."
        )

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("dropshipper_wallet_transactions", schema=None) as batch_op:
            batch_op.drop_constraint(op.f(_CONSTRAINT_NAME), type_="check")
            batch_op.create_check_constraint(op.f(_CONSTRAINT_NAME), _OLD_WALLET_ENTRY_CHECK)
    else:
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"DROP CONSTRAINT IF EXISTS {_CONSTRAINT_NAME}"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"ADD CONSTRAINT {_CONSTRAINT_NAME} CHECK ({_OLD_WALLET_ENTRY_CHECK}) NOT VALID"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"VALIDATE CONSTRAINT {_CONSTRAINT_NAME}"
            )
        )
