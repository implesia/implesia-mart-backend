"""Idempotent backfill script for dropshipper_wallet_transactions.running_balance (Phase 2 / F5).

Defaults to --dry-run (read-only). Pass --apply to fill NULL running_balance cells without
modifying any transaction amounts, timestamps, or deleting any rows.

Usage:
    uv run python scripts/backfill_wallet_running_balances.py           # dry-run
    uv run python scripts/backfill_wallet_running_balances.py --apply   # apply updates
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import SessionLocal
from app.models.dropshipping import (
    DropshipperProfile,
    DropshipperWalletTransaction,
    WalletBucket,
    WalletEntryType,
)


async def backfill_running_balances(db: AsyncSession, *, apply: bool = False) -> dict[str, int]:
    profiles = list((await db.scalars(select(DropshipperProfile))).all())
    partners_checked = 0
    rows_needing_update = 0

    for profile in profiles:
        partners_checked += 1
        txs = list(
            (
                await db.scalars(
                    select(DropshipperWalletTransaction)
                    .where(DropshipperWalletTransaction.dropshipper_id == profile.user_id)
                    .order_by(
                        DropshipperWalletTransaction.created_at.asc(),
                        DropshipperWalletTransaction.id.asc(),
                    )
                )
            ).all()
        )
        pending = 0
        available = 0
        locked = 0
        for tx in txs:
            et = tx.entry_type
            amt = int(tx.amount)
            if et == WalletEntryType.CREDIT_PENDING.value:
                pending += amt
                computed = pending
            elif et == WalletEntryType.UNLOCK_AVAILABLE.value:
                pending -= amt
                available += amt
                computed = available
            elif et == WalletEntryType.DEBIT_RTO.value:
                if tx.balance_bucket == WalletBucket.PENDING.value:
                    pending += amt
                    computed = pending
                else:
                    available += amt
                    computed = available
            elif et == WalletEntryType.DEBIT_WITHDRAWAL_LOCK.value:
                available += amt
                locked -= amt
                computed = available
            elif et == WalletEntryType.WITHDRAWAL_PAID.value:
                locked += amt
                computed = locked
            elif et == WalletEntryType.WITHDRAWAL_REFUND.value:
                locked -= amt
                available += amt
                computed = available
            else:
                available += amt
                computed = available

            if tx.running_balance is None:
                rows_needing_update += 1
                if apply:
                    tx.running_balance = computed

    if apply and rows_needing_update > 0:
        await db.commit()
    return {
        "partners_checked": partners_checked,
        "rows_needing_update": rows_needing_update,
        "applied": 1 if apply else 0,
    }


async def _main(apply: bool) -> None:
    async with SessionLocal() as db:
        result = await backfill_running_balances(db, apply=apply)
    mode = "APPLY" if apply else "DRY-RUN"
    print(
        f"[{mode}] partners_checked={result['partners_checked']} "
        f"rows_needing_update={result['rows_needing_update']}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backfill wallet ledger running_balance.")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write computed running_balance where NULL (default is dry-run).",
    )
    args = parser.parse_args()
    asyncio.run(_main(apply=bool(args.apply)))
