"""Phase 39: Dynamic SaaS subscription plans, subscriptions, manual payments & wallet entry type.

Revision ID: 0121
Revises: 0120
Create Date: 2026-11-29
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0121"
down_revision: str | None = "0120"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_NEW_WALLET_ENTRY_CHECK = (
    "entry_type IN ('credit_pending', 'unlock_available', 'debit_rto', "
    "'debit_withdrawal_lock', 'withdrawal_paid', 'withdrawal_refund', "
    "'credit_topup', 'admin_adjustment', 'subscription_payment')"
)
_OLD_WALLET_ENTRY_CHECK = (
    "entry_type IN ('credit_pending', 'unlock_available', 'debit_rto', "
    "'debit_withdrawal_lock', 'withdrawal_paid', 'withdrawal_refund', "
    "'credit_topup', 'admin_adjustment')"
)


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    id_sql = ":id" if is_sqlite else "CAST(:id AS UUID)"

    # 1. Create `dropshipper_plans`
    op.create_table(
        "dropshipper_plans",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slug", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("description", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("monthly_price", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("yearly_price", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_external_products", sa.Integer(), nullable=True),
        sa.Column("max_monthly_offline_orders", sa.Integer(), nullable=True),
        sa.Column("allow_landing_funnel", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "allow_incomplete_recovery", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("allow_capi_and_gtm", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("allow_custom_domain", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("allow_own_courier_api", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("hide_powered_by", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dropshipper_plans")),
        sa.UniqueConstraint("slug", name=op.f("uq_dropshipper_plans_slug")),
        sa.CheckConstraint(
            "monthly_price >= 0 AND yearly_price >= 0",
            name=op.f("ck_dropshipper_plans_prices_non_negative"),
        ),
    )

    # Seed 3 default plans: starter (Free), growth (499/4990), business (999/9990)
    default_plans = [
        {
            "slug": "starter",
            "name": "Starter",
            "description": (
                "Free forever for Implesia Mart dropshipping with essential storefront tools."
            ),
            "monthly_price": 0,
            "yearly_price": 0,
            "max_external_products": 5,
            "max_monthly_offline_orders": 30,
            "allow_landing_funnel": False,
            "allow_incomplete_recovery": False,
            "allow_capi_and_gtm": False,
            "allow_custom_domain": False,
            "allow_own_courier_api": False,
            "hide_powered_by": False,
            "is_active": True,
            "sort_order": 1,
        },
        {
            "slug": "growth",
            "name": "Growth",
            "description": (
                "High-converting landing funnels, incomplete checkout recovery, Meta CAPI & GTM."
            ),
            "monthly_price": 499,
            "yearly_price": 4990,
            "max_external_products": 100,
            "max_monthly_offline_orders": None,
            "allow_landing_funnel": True,
            "allow_incomplete_recovery": True,
            "allow_capi_and_gtm": True,
            "allow_custom_domain": False,
            "allow_own_courier_api": False,
            "hide_powered_by": True,
            "is_active": True,
            "sort_order": 2,
        },
        {
            "slug": "business",
            "name": "Business",
            "description": (
                "Unlimited external products, custom domain, own courier API & full white-label."
            ),
            "monthly_price": 999,
            "yearly_price": 9990,
            "max_external_products": None,
            "max_monthly_offline_orders": None,
            "allow_landing_funnel": True,
            "allow_incomplete_recovery": True,
            "allow_capi_and_gtm": True,
            "allow_custom_domain": True,
            "allow_own_courier_api": True,
            "hide_powered_by": True,
            "is_active": True,
            "sort_order": 3,
        },
    ]
    for plan in default_plans:
        params = {"id": str(uuid.uuid4()), **plan}
        if is_sqlite:
            bind.execute(
                sa.text(
                    f"""
                    INSERT OR IGNORE INTO dropshipper_plans (
                        id, slug, name, description, monthly_price, yearly_price,
                        max_external_products, max_monthly_offline_orders,
                        allow_landing_funnel, allow_incomplete_recovery, allow_capi_and_gtm,
                        allow_custom_domain, allow_own_courier_api, hide_powered_by,
                        is_active, sort_order
                    ) VALUES (
                        {id_sql}, :slug, :name, :description, :monthly_price, :yearly_price,
                        :max_external_products, :max_monthly_offline_orders,
                        :allow_landing_funnel, :allow_incomplete_recovery, :allow_capi_and_gtm,
                        :allow_custom_domain, :allow_own_courier_api, :hide_powered_by,
                        :is_active, :sort_order
                    )
                    """
                ),
                params,
            )
        else:
            bind.execute(
                sa.text(
                    f"""
                    INSERT INTO dropshipper_plans (
                        id, slug, name, description, monthly_price, yearly_price,
                        max_external_products, max_monthly_offline_orders,
                        allow_landing_funnel, allow_incomplete_recovery, allow_capi_and_gtm,
                        allow_custom_domain, allow_own_courier_api, hide_powered_by,
                        is_active, sort_order
                    ) VALUES (
                        {id_sql}, :slug, :name, :description, :monthly_price, :yearly_price,
                        :max_external_products, :max_monthly_offline_orders,
                        :allow_landing_funnel, :allow_incomplete_recovery, :allow_capi_and_gtm,
                        :allow_custom_domain, :allow_own_courier_api, :hide_powered_by,
                        :is_active, :sort_order
                    )
                    ON CONFLICT (slug) DO NOTHING
                    """
                ),
                params,
            )

    # 2. Create `dropshipper_subscriptions`
    op.create_table(
        "dropshipper_subscriptions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dropshipper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False, server_default="monthly"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("auto_renew", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("grace_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("warned_7d_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("warned_3d_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("warned_1d_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dropshipper_subscriptions")),
        sa.ForeignKeyConstraint(
            ["dropshipper_id"],
            ["users.id"],
            name=op.f("fk_dropshipper_subscriptions_dropshipper_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["dropshipper_plans.id"],
            name=op.f("fk_dropshipper_subscriptions_plan_id_dropshipper_plans"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "dropshipper_id", name=op.f("uq_dropshipper_subscriptions_dropshipper_id")
        ),
        sa.CheckConstraint(
            "billing_cycle IN ('monthly', 'yearly')",
            name=op.f("ck_dropshipper_subscriptions_billing_cycle_known"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'grace', 'expired')",
            name=op.f("ck_dropshipper_subscriptions_status_known"),
        ),
    )

    # 3. Create `dropshipper_plan_payment_requests`
    op.create_table(
        "dropshipper_plan_payment_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dropshipper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False, server_default="monthly"),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("payment_method", sa.String(length=32), nullable=False, server_default="bkash"),
        sa.Column("sender_number", sa.String(length=32), nullable=False),
        sa.Column("transaction_id", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("admin_note", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("processed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dropshipper_plan_payment_requests")),
        sa.ForeignKeyConstraint(
            ["dropshipper_id"],
            ["users.id"],
            name=op.f("fk_dropshipper_plan_payment_requests_dropshipper_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["dropshipper_plans.id"],
            name=op.f("fk_dropshipper_plan_payment_requests_plan_id_dropshipper_plans"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["processed_by"],
            ["users.id"],
            name=op.f("fk_dropshipper_plan_payment_requests_processed_by_users"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "billing_cycle IN ('monthly', 'yearly')",
            name=op.f("ck_dropshipper_plan_payment_requests_billing_cycle_known"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name=op.f("ck_dropshipper_plan_payment_requests_status_known"),
        ),
        sa.CheckConstraint(
            "amount >= 0",
            name=op.f("ck_dropshipper_plan_payment_requests_amount_non_negative"),
        ),
    )
    op.create_index(
        op.f("ix_dropshipper_plan_payment_requests_dropshipper_id"),
        "dropshipper_plan_payment_requests",
        ["dropshipper_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_dropshipper_plan_payment_requests_status"),
        "dropshipper_plan_payment_requests",
        ["status"],
        unique=False,
    )

    # 4. Widen `dropshipper_wallet_transactions.entry_type` CHECK to include `subscription_payment`
    if is_sqlite:
        with op.batch_alter_table("dropshipper_wallet_transactions", schema=None) as batch_op:
            batch_op.drop_constraint(
                op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
                type_="check",
            )
            batch_op.create_check_constraint(
                op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
                _NEW_WALLET_ENTRY_CHECK,
            )
    else:
        op.drop_constraint(
            op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
            "dropshipper_wallet_transactions",
            type_="check",
        )
        op.create_check_constraint(
            op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
            "dropshipper_wallet_transactions",
            _NEW_WALLET_ENTRY_CHECK,
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    if is_sqlite:
        with op.batch_alter_table("dropshipper_wallet_transactions", schema=None) as batch_op:
            batch_op.drop_constraint(
                op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
                type_="check",
            )
            batch_op.create_check_constraint(
                op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
                _OLD_WALLET_ENTRY_CHECK,
            )
    else:
        op.drop_constraint(
            op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
            "dropshipper_wallet_transactions",
            type_="check",
        )
        op.create_check_constraint(
            op.f("ck_dropshipper_wallet_transactions_entry_type_known"),
            "dropshipper_wallet_transactions",
            _OLD_WALLET_ENTRY_CHECK,
        )

    op.drop_index(
        op.f("ix_dropshipper_plan_payment_requests_status"),
        table_name="dropshipper_plan_payment_requests",
    )
    op.drop_index(
        op.f("ix_dropshipper_plan_payment_requests_dropshipper_id"),
        table_name="dropshipper_plan_payment_requests",
    )
    op.drop_table("dropshipper_plan_payment_requests")
    op.drop_table("dropshipper_subscriptions")
    op.drop_table("dropshipper_plans")
