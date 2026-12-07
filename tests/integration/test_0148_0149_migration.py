"""Postgres integration tests for migrations 0148 & 0149 and row-lock concurrency."""

from __future__ import annotations

import asyncio
import importlib.util
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.dropshipper_subscription import (
    DropshipperPlan,
    DropshipperPlanPaymentRequest,
    DropshipperSubscriptionPeriod,
    PlanPaymentStatus,
)
from app.models.dropshipping import (
    DropshipperPayoutRequest,
    DropshipperProfile,
    DropshipperStatus,
    DropshipperWalletTransaction,
    DropshippingSettings,
    WalletEntryType,
)
from app.models.user import User, UserRole
from app.schemas.dropshipper_subscription import SubscribeWalletRequest
from app.schemas.dropshipping import DropshipperPayoutCreateRequest
from app.services import dropship_subscription_service, dropship_wallet_service

pytestmark = pytest.mark.postgres

MIG_0148 = (
    Path(__file__).parents[2] / "alembic" / "versions" / "0148_trx_id_normalized_and_idempotency.py"
)
MIG_0149 = (
    Path(__file__).parents[2] / "alembic" / "versions" / "0149_wallet_profit_clawback_entry_type.py"
)


def _load_mod(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _run_alembic_op(pg: async_sessionmaker[AsyncSession], mod: Any, direction: str) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    def go(sync_conn: Any) -> None:
        ctx = MigrationContext.configure(sync_conn)
        with ctx.begin_transaction(), Operations.context(ctx):
            getattr(mod, direction)()

    engine = pg.kw["bind"]
    async with engine.connect() as conn:
        await conn.run_sync(go)


async def test_0148_backfill_preserves_duplicates_and_downgrades_cleanly(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    m148 = _load_mod(MIG_0148, "migration_0148")
    assert m148.revision == "0148"
    assert m148.down_revision == "0147"

    # Seed user + unique row + two pre-existing duplicate rows, then downgrade -> upgrade
    uid = uuid.uuid4()
    unique_id = uuid.uuid4()
    dup1_id = uuid.uuid4()
    dup2_id = uuid.uuid4()

    await _run_alembic_op(pg, m148, "downgrade")

    try:
        async with pg() as db:
            await db.execute(
                text(
                    "INSERT INTO users (id, email, full_name, password_hash, role, is_active) "
                    "VALUES (:id, :email, 'Mig User', 'x', 'dropshipper', true)"
                ),
                {"id": uid, "email": f"mig148-{uid.hex[:6]}@example.com"},
            )
            await db.execute(
                text(
                    "INSERT INTO dropshipper_topup_requests "
                    "(id, dropshipper_id, amount, payment_method, "
                    "sender_number, transaction_id, status) "
                    "VALUES "
                    "(:u1, :uid, 500, 'bkash', '01700000001', ' unique 01 ', 'pending'),"
                    "(:d1, :uid, 500, 'bkash', '01700000001', 'DUP999', 'pending'),"
                    "(:d2, :uid, 500, 'bkash', '01700000001', ' dup 999 ', 'approved')"
                ),
                {"u1": unique_id, "d1": dup1_id, "d2": dup2_id, "uid": uid},
            )
            await db.commit()

        await _run_alembic_op(pg, m148, "upgrade")

        async with pg() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT id, transaction_id, trx_id_normalized "
                        "FROM dropshipper_topup_requests WHERE dropshipper_id = :uid"
                    ),
                    {"uid": uid},
                )
            ).fetchall()
            by_id = {r[0]: (r[1], r[2]) for r in rows}
            # All 3 rows survived untouched
            assert len(by_id) == 3
            assert by_id[unique_id] == (" unique 01 ", "UNIQUE01")
            # Pre-existing duplicates kept original transaction_id and left trx_id_normalized NULL
            assert by_id[dup1_id] == ("DUP999", None)
            assert by_id[dup2_id] == (" dup 999 ", None)

        # Downgrade and re-upgrade cleanly
        await _run_alembic_op(pg, m148, "downgrade")
        await _run_alembic_op(pg, m148, "upgrade")
    finally:
        async with pg() as db:
            cols = (
                (
                    await db.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = 'dropshipper_topup_requests'"
                        )
                    )
                )
                .scalars()
                .all()
            )
        if "trx_id_normalized" not in cols:
            await _run_alembic_op(pg, m148, "upgrade")


async def test_pg_concurrent_wallet_subscribe_approve_and_payout(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    partner_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    suffix = partner_id.hex[:6]

    async with pg() as db:
        ds = await db.scalar(select(DropshippingSettings).limit(1))
        if ds is None:
            ds = DropshippingSettings(
                enabled=True,
                launch_free_mode=False,
                min_withdrawal_amount=500,
                negative_wallet_limit=-500,
            )
            db.add(ds)
        else:
            ds.enabled = True
            ds.launch_free_mode = False
        await dropship_subscription_service.ensure_default_plans(db)
        partner = User(
            id=partner_id,
            email=f"conc-{suffix}@example.com",
            full_name="Concurrent Partner",
            password_hash="x",
            role=UserRole.DROPSHIPPER.value,
            is_active=True,
        )
        admin = User(
            id=admin_id,
            email=f"conc-admin-{suffix}@example.com",
            full_name="Concurrent Admin",
            password_hash="x",
            role=UserRole.SUPERADMIN.value,
            is_active=True,
        )
        db.add_all([partner, admin])
        await db.flush()
        db.add(
            DropshipperProfile(
                user_id=partner_id,
                shop_name=f"Conc Shop {suffix}",
                shop_slug=f"conc-shop-{suffix}",
                shop_phone="01700000011",
                payout_method="bkash",
                payout_account_number="01700000011",
                status=DropshipperStatus.APPROVED.value,
                available_balance=5000,
            )
        )
        growth = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == "growth"))
        assert growth is not None
        growth_id = growth.id
        pay_req = DropshipperPlanPaymentRequest(
            dropshipper_id=partner_id,
            plan_id=growth_id,
            billing_cycle="monthly",
            amount=growth.monthly_price,
            payment_method="bkash",
            sender_number="01700000011",
            transaction_id=f"CONC{suffix.upper()}",
            trx_id_normalized=f"CONC{suffix.upper()}",
            status=PlanPaymentStatus.PENDING.value,
        )
        db.add(pay_req)
        await db.commit()
        pay_req_id = pay_req.id

    # 1. Concurrent wallet subscribe with same Idempotency-Key -> 1 debit
    sub_key = f"sub-conc-{suffix}"

    async def _do_sub() -> None:
        async with pg() as s:
            u = await s.get(User, partner_id)
            assert u is not None
            await dropship_subscription_service.subscribe_with_wallet(
                s,
                u,
                SubscribeWalletRequest(plan_id=growth_id, billing_cycle="monthly"),
                idempotency_key=sub_key,
            )

    await asyncio.gather(_do_sub(), _do_sub())

    # 2. Concurrent admin approve on same plan payment -> 1 activation
    async def _do_approve() -> None:
        async with pg() as s:
            a = await s.get(User, admin_id)
            assert a is not None
            await dropship_subscription_service.admin_approve_plan_payment(
                s, pay_req_id, a, admin_note="ok"
            )

    await asyncio.gather(_do_approve(), _do_approve())

    # 3. Concurrent payout with same Idempotency-Key -> 1 payout
    payout_key = f"payout-conc-{suffix}"

    async def _do_payout() -> None:
        async with pg() as s:
            u = await s.get(User, partner_id)
            assert u is not None
            await dropship_wallet_service.create_payout_request(
                s,
                u,
                DropshipperPayoutCreateRequest(
                    amount=600,
                    payout_method="bkash",
                    payout_account_number="01700000011",
                    payout_account_name="Concurrent Partner",
                ),
                idempotency_key=payout_key,
            )

    await asyncio.gather(_do_payout(), _do_payout())

    async with pg() as db:
        sub_debits = int(
            await db.scalar(
                select(func.count(DropshipperWalletTransaction.id)).where(
                    DropshipperWalletTransaction.dropshipper_id == partner_id,
                    DropshipperWalletTransaction.entry_type
                    == WalletEntryType.SUBSCRIPTION_PAYMENT.value,
                )
            )
            or 0
        )
        periods = int(
            await db.scalar(
                select(func.count(DropshipperSubscriptionPeriod.id)).where(
                    DropshipperSubscriptionPeriod.dropshipper_id == partner_id
                )
            )
            or 0
        )
        payouts = int(
            await db.scalar(
                select(func.count(DropshipperPayoutRequest.id)).where(
                    DropshipperPayoutRequest.dropshipper_id == partner_id
                )
            )
            or 0
        )
        assert sub_debits == 1
        assert periods == 2  # 1 from wallet subscribe + 1 from admin approve
        assert payouts == 1


async def test_0149_upgrade_downgrade_and_guard_against_clawback_rows(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    m149 = _load_mod(MIG_0149, "migration_0149")
    assert m149.revision == "0149"
    assert m149.down_revision == "0148"

    uid = uuid.uuid4()
    tx_id = uuid.uuid4()
    async with pg() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, full_name, password_hash, role, is_active) "
                "VALUES (:id, :email, 'Mig149 User', 'x', 'dropshipper', true)"
            ),
            {"id": uid, "email": f"mig149-{uid.hex[:6]}@example.com"},
        )
        # Under 0149, profit_clawback entry_type is allowed
        await db.execute(
            text(
                "INSERT INTO dropshipper_wallet_transactions "
                "(id, dropshipper_id, entry_type, amount, balance_bucket, "
                "idempotency_key, note) "
                "VALUES (:tid, :uid, 'profit_clawback', -100, 'available', :ikey, 'test clawback')"
            ),
            {"tid": tx_id, "uid": uid, "ikey": f"clawback:{tx_id}"},
        )
        await db.commit()

    # Downgrade MUST fail with a clear RuntimeError while profit_clawback rows exist
    with pytest.raises(RuntimeError, match="profit_clawback"):
        await _run_alembic_op(pg, m149, "downgrade")

    # Remove the test clawback row; downgrade and re-upgrade must succeed cleanly
    async with pg() as db:
        await db.execute(
            text("DELETE FROM dropshipper_wallet_transactions WHERE id = :tid"),
            {"tid": tx_id},
        )
        await db.commit()

    try:
        await _run_alembic_op(pg, m149, "downgrade")
        await _run_alembic_op(pg, m149, "upgrade")
    finally:
        # Ensure constraint is left at 0149 state
        async with pg() as db:
            condef = await db.scalar(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_dropshipper_wallet_transactions_entry_type_known'"
                )
            )
        if not condef or "profit_clawback" not in str(condef):
            await _run_alembic_op(pg, m149, "upgrade")


async def test_pg_concurrent_same_key_topup_plan_payment_and_cross_table_trx(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    from app.core.exceptions import ConflictError
    from app.models.dropshipping import DropshipperTopupRequest
    from app.schemas.dropshipper_subscription import ManualPlanPaymentCreateRequest
    from app.schemas.dropshipping import DropshipperTopupCreateRequest

    partner_id = uuid.uuid4()
    suffix = partner_id.hex[:6]

    async with pg() as db:
        await dropship_subscription_service.ensure_default_plans(db)
        db.add(
            User(
                id=partner_id,
                email=f"conc-trx-{suffix}@example.com",
                full_name="Concurrent Trx Partner",
                password_hash="x",
                role=UserRole.DROPSHIPPER.value,
                is_active=True,
            )
        )
        await db.flush()
        db.add(
            DropshipperProfile(
                user_id=partner_id,
                shop_name=f"Conc Trx Shop {suffix}",
                shop_slug=f"conc-trx-shop-{suffix}",
                shop_phone="01700000022",
                payout_method="bkash",
                payout_account_number="01700000022",
                status=DropshipperStatus.APPROVED.value,
                available_balance=1000,
            )
        )
        growth = await db.scalar(select(DropshipperPlan).where(DropshipperPlan.slug == "growth"))
        assert growth is not None
        growth_id = growth.id
        await db.commit()

    # 1. Two concurrent same-key top-up requests -> both return same row ID (no 500, no 409)
    topup_key = f"topup-same-{suffix}"
    topup_trx = f"SAMETOPUP{suffix.upper()}"

    async def _do_same_key_topup() -> uuid.UUID:
        async with pg() as s:
            u = await s.get(User, partner_id)
            assert u is not None
            res = await dropship_wallet_service.create_topup_request(
                s,
                u,
                DropshipperTopupCreateRequest(
                    amount=500,
                    payment_method="bkash",
                    sender_number="01700000022",
                    transaction_id=topup_trx,
                ),
                idempotency_key=topup_key,
            )
            return res.id

    t_id1, t_id2 = await asyncio.gather(_do_same_key_topup(), _do_same_key_topup())
    assert t_id1 == t_id2

    # 2. Two concurrent same-key manual plan payments -> both return same row ID (no 500, no 409)
    plan_key = f"plan-same-{suffix}"
    plan_trx = f"SAMEPLAN{suffix.upper()}"

    async def _do_same_key_plan() -> uuid.UUID:
        async with pg() as s:
            u = await s.get(User, partner_id)
            assert u is not None
            res = await dropship_subscription_service.create_manual_payment_request(
                s,
                u,
                ManualPlanPaymentCreateRequest(
                    plan_id=growth_id,
                    billing_cycle="monthly",
                    payment_method="bkash",
                    sender_number="01700000022",
                    transaction_id=plan_trx,
                ),
                idempotency_key=plan_key,
            )
            return res.id

    p_id1, p_id2 = await asyncio.gather(_do_same_key_plan(), _do_same_key_plan())
    assert p_id1 == p_id2

    # 3. Concurrent top-up + manual plan payment with SAME TrxID -> exactly 1 succeeds, 1 gets 409
    shared_trx = f"CROSSRACE{suffix.upper()}"

    async def _race_topup() -> str:
        try:
            async with pg() as s:
                u = await s.get(User, partner_id)
                assert u is not None
                await dropship_wallet_service.create_topup_request(
                    s,
                    u,
                    DropshipperTopupCreateRequest(
                        amount=500,
                        payment_method="bkash",
                        sender_number="01700000022",
                        transaction_id=shared_trx,
                    ),
                    idempotency_key=f"race-t-{suffix}",
                )
            return "ok"
        except ConflictError as exc:
            assert exc.code == "duplicate_trx_id"
            return "conflict"

    async def _race_plan() -> str:
        try:
            async with pg() as s:
                u = await s.get(User, partner_id)
                assert u is not None
                await dropship_subscription_service.create_manual_payment_request(
                    s,
                    u,
                    ManualPlanPaymentCreateRequest(
                        plan_id=growth_id,
                        billing_cycle="monthly",
                        payment_method="bkash",
                        sender_number="01700000022",
                        transaction_id=f" {shared_trx.lower()} ",
                    ),
                    idempotency_key=f"race-p-{suffix}",
                )
            return "ok"
        except ConflictError as exc:
            assert exc.code == "duplicate_trx_id"
            return "conflict"

    outcomes = await asyncio.gather(_race_topup(), _race_plan())
    assert sorted(outcomes) == ["conflict", "ok"]

    async with pg() as db:
        topup_cnt = int(
            await db.scalar(
                select(func.count(DropshipperTopupRequest.id)).where(
                    DropshipperTopupRequest.dropshipper_id == partner_id,
                    DropshipperTopupRequest.idempotency_key == topup_key,
                )
            )
            or 0
        )
        plan_cnt = int(
            await db.scalar(
                select(func.count(DropshipperPlanPaymentRequest.id)).where(
                    DropshipperPlanPaymentRequest.dropshipper_id == partner_id,
                    DropshipperPlanPaymentRequest.idempotency_key == plan_key,
                )
            )
            or 0
        )
        assert topup_cnt == 1
        assert plan_cnt == 1
