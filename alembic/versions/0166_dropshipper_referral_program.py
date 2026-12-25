"""Add 1-level Dropshipper Referral Program config, profile referral columns,
dropshipper_referral_rewards table, and 'referral_bonus' wallet entry type.

Revision ID: 0166
Revises: 0165
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0166"
down_revision: str | None = "0165"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WALLET_CONSTRAINT = "ck_dropshipper_wallet_transactions_entry_type_known"
_OLD_WALLET_ENTRY_CHECK = (
    "entry_type IN ('credit_pending', 'unlock_available', 'debit_rto', "
    "'debit_withdrawal_lock', 'withdrawal_paid', 'withdrawal_refund', "
    "'credit_topup', 'admin_adjustment', 'subscription_payment', 'profit_clawback')"
)
_NEW_WALLET_ENTRY_CHECK = (
    "entry_type IN ('credit_pending', 'unlock_available', 'debit_rto', "
    "'debit_withdrawal_lock', 'withdrawal_paid', 'withdrawal_refund', "
    "'credit_topup', 'admin_adjustment', 'subscription_payment', "
    "'profit_clawback', 'referral_bonus')"
)


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(col["name"] == column for col in sa.inspect(op.get_bind()).get_columns(table))


def _has_index(table: str, index_name: str) -> bool:
    return any(idx["name"] == index_name for idx in sa.inspect(op.get_bind()).get_indexes(table))


def _update_wallet_check(check_expr: str) -> None:
    bind = op.get_bind()
    if not _has_table("dropshipper_wallet_transactions"):
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("dropshipper_wallet_transactions", schema=None) as batch_op:
            batch_op.drop_constraint(op.f(_WALLET_CONSTRAINT), type_="check")
            batch_op.create_check_constraint(op.f(_WALLET_CONSTRAINT), check_expr)
    else:
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"DROP CONSTRAINT IF EXISTS {_WALLET_CONSTRAINT}"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"ADD CONSTRAINT {_WALLET_CONSTRAINT} CHECK ({check_expr}) NOT VALID"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE dropshipper_wallet_transactions "
                f"VALIDATE CONSTRAINT {_WALLET_CONSTRAINT}"
            )
        )


def upgrade() -> None:
    # 1. Dynamic referral config columns on dropshipping_settings
    if _has_table("dropshipping_settings"):
        settings_cols: list[tuple[str, sa.Column[object]]] = [
            (
                "referral_enabled",
                sa.Column(
                    "referral_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")
                ),
            ),
            (
                "referral_min_delivered_orders",
                sa.Column(
                    "referral_min_delivered_orders",
                    sa.Integer(),
                    nullable=False,
                    server_default="5",
                ),
            ),
            (
                "referral_delivery_bonus_referrer",
                sa.Column(
                    "referral_delivery_bonus_referrer",
                    sa.Integer(),
                    nullable=False,
                    server_default="250",
                ),
            ),
            (
                "referral_delivery_bonus_referee",
                sa.Column(
                    "referral_delivery_bonus_referee",
                    sa.Integer(),
                    nullable=False,
                    server_default="100",
                ),
            ),
            (
                "referral_plan_bonus_monthly_pct",
                sa.Column(
                    "referral_plan_bonus_monthly_pct",
                    sa.Integer(),
                    nullable=False,
                    server_default="20",
                ),
            ),
            (
                "referral_plan_bonus_yearly_pct",
                sa.Column(
                    "referral_plan_bonus_yearly_pct",
                    sa.Integer(),
                    nullable=False,
                    server_default="10",
                ),
            ),
        ]
        for col_name, col_def in settings_cols:
            if not _has_column("dropshipping_settings", col_name):
                op.add_column("dropshipping_settings", col_def)

    # 2. Nullable referral_code (unique) & referred_by_id on dropshipper_profiles
    if _has_table("dropshipper_profiles"):
        if not _has_column("dropshipper_profiles", "referral_code"):
            op.add_column(
                "dropshipper_profiles",
                sa.Column("referral_code", sa.String(length=24), nullable=True),
            )
        if not _has_index("dropshipper_profiles", "uq_dropshipper_profiles_referral_code"):
            op.create_index(
                "uq_dropshipper_profiles_referral_code",
                "dropshipper_profiles",
                ["referral_code"],
                unique=True,
            )
        if not _has_column("dropshipper_profiles", "referred_by_id"):
            op.add_column(
                "dropshipper_profiles",
                sa.Column(
                    "referred_by_id",
                    sa.Uuid(),
                    sa.ForeignKey("users.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
        if not _has_index("dropshipper_profiles", "ix_dropshipper_profiles_referred_by_id"):
            op.create_index(
                "ix_dropshipper_profiles_referred_by_id",
                "dropshipper_profiles",
                ["referred_by_id"],
            )

    # 3. Additive dropshipper_referral_rewards table
    if not _has_table("dropshipper_referral_rewards"):
        op.create_table(
            "dropshipper_referral_rewards",
            sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
            sa.Column(
                "referrer_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "referee_id",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("reward_type", sa.String(length=40), nullable=False),
            sa.Column("amount_bdt", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("trigger_ref", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="credited"),
            sa.Column("fraud_reason", sa.String(length=200), nullable=True),
            sa.Column(
                "wallet_tx_id",
                sa.Uuid(),
                sa.ForeignKey("dropshipper_wallet_transactions.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "referrer_id",
                "referee_id",
                "reward_type",
                name="uq_ds_referral_rewards_pair_type",
            ),
            sa.CheckConstraint(
                "reward_type IN ('delivery_milestone_referrer', "
                "'delivery_milestone_referee', 'first_paid_plan_referrer')",
                name="ck_ds_referral_rewards_type_known",
            ),
            sa.CheckConstraint(
                "status IN ('credited', 'blocked_fraud', 'skipped')",
                name="ck_ds_referral_rewards_status_known",
            ),
            sa.CheckConstraint(
                "amount_bdt >= 0",
                name="ck_ds_referral_rewards_amount_non_negative",
            ),
        )
        op.create_index(
            "ix_ds_referral_rewards_referrer_id", "dropshipper_referral_rewards", ["referrer_id"]
        )
        op.create_index(
            "ix_ds_referral_rewards_referee_id", "dropshipper_referral_rewards", ["referee_id"]
        )
        op.create_index(
            "ix_ds_referral_rewards_wallet_tx_id",
            "dropshipper_referral_rewards",
            ["wallet_tx_id"],
        )
        op.create_index(
            "ix_ds_referral_rewards_created_at",
            "dropshipper_referral_rewards",
            ["created_at"],
        )

    # 4. Widen dropshipper_wallet_transactions.entry_type check constraint for 'referral_bonus'
    _update_wallet_check(_NEW_WALLET_ENTRY_CHECK)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table("dropshipper_wallet_transactions"):
        bonus_count = int(
            bind.execute(
                sa.text(
                    "SELECT COUNT(*) FROM dropshipper_wallet_transactions "
                    "WHERE entry_type = 'referral_bonus'"
                )
            ).scalar()
            or 0
        )
        if bonus_count > 0:
            raise RuntimeError(
                f"Cannot downgrade migration 0166: {bonus_count} "
                f"dropshipper_wallet_transactions row(s) have entry_type='referral_bonus'."
            )
        _update_wallet_check(_OLD_WALLET_ENTRY_CHECK)

    if _has_table("dropshipper_referral_rewards"):
        for idx in (
            "ix_ds_referral_rewards_created_at",
            "ix_ds_referral_rewards_wallet_tx_id",
            "ix_ds_referral_rewards_referee_id",
            "ix_ds_referral_rewards_referrer_id",
        ):
            if _has_index("dropshipper_referral_rewards", idx):
                op.drop_index(idx, table_name="dropshipper_referral_rewards")
        op.drop_table("dropshipper_referral_rewards")

    if _has_table("dropshipper_profiles"):
        for idx in (
            "ix_dropshipper_profiles_referred_by_id",
            "uq_dropshipper_profiles_referral_code",
        ):
            if _has_index("dropshipper_profiles", idx):
                op.drop_index(idx, table_name="dropshipper_profiles")
        with op.batch_alter_table("dropshipper_profiles") as batch_op:
            if _has_column("dropshipper_profiles", "referred_by_id"):
                batch_op.drop_column("referred_by_id")
            if _has_column("dropshipper_profiles", "referral_code"):
                batch_op.drop_column("referral_code")

    if _has_table("dropshipping_settings"):
        with op.batch_alter_table("dropshipping_settings") as batch_op:
            for col_name in (
                "referral_plan_bonus_yearly_pct",
                "referral_plan_bonus_monthly_pct",
                "referral_delivery_bonus_referee",
                "referral_delivery_bonus_referrer",
                "referral_min_delivered_orders",
                "referral_enabled",
            ):
                if _has_column("dropshipping_settings", col_name):
                    batch_op.drop_column(col_name)
