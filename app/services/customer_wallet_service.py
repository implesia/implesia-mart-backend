from __future__ import annotations

import math
from uuid import UUID

from sqlalchemy import desc, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, UnprocessableError
from app.models.customer_wishlist_wallet import (
    CustomerWallet,
    CustomerWalletEntryType,
    CustomerWalletTransaction,
)
from app.models.user import User
from app.schemas.customer_wishlist_wallet import (
    AdminCustomerWalletRead,
    AdminWalletAdjustmentWrite,
    CustomerWalletRead,
    CustomerWalletTransactionRead,
    CustomerWalletTransactionsPage,
)


async def ensure_wallet(db: AsyncSession, user_id: UUID) -> CustomerWallet:
    wallet = await db.scalar(select(CustomerWallet).where(CustomerWallet.user_id == user_id))
    if wallet is not None:
        return wallet
    wallet = CustomerWallet(user_id=user_id, balance=0, total_credited=0, total_debited=0)
    try:
        async with db.begin_nested():
            db.add(wallet)
            await db.flush()
    except IntegrityError:
        wallet = await db.scalar(select(CustomerWallet).where(CustomerWallet.user_id == user_id))
        assert wallet is not None
    return wallet


async def get_balance(db: AsyncSession, user_id: UUID) -> int:
    bal = await db.scalar(select(CustomerWallet.balance).where(CustomerWallet.user_id == user_id))
    return int(bal or 0)


async def apply_delta(
    db: AsyncSession,
    *,
    user_id: UUID,
    delta: int,
    entry_type: CustomerWalletEntryType,
    order_id: UUID | None = None,
    order_number: str = "",
    actor: User | None = None,
    note: str = "",
    commit: bool = True,
) -> tuple[CustomerWallet, CustomerWalletTransaction]:
    """Atomically credit (delta > 0) or debit (delta < 0) a customer wallet.

    Uses a guarded SQL UPDATE (`WHERE balance >= :debit`) so concurrent requests can
    never drive `balance` below zero. Appends an immutable ledger row in the same DB transaction.
    """
    if delta == 0:
        raise UnprocessableError("Amount must be non-zero.")

    wallet = await ensure_wallet(db, user_id)

    if delta < 0:
        debit = abs(delta)
        res = await db.execute(
            update(CustomerWallet)
            .where(CustomerWallet.id == wallet.id, CustomerWallet.balance >= debit)
            .values(
                balance=CustomerWallet.balance - debit,
                total_debited=CustomerWallet.total_debited + debit,
            )
            .returning(CustomerWallet.balance)
        )
        new_balance = res.scalar_one_or_none()
        if new_balance is None:
            raise UnprocessableError("Insufficient wallet balance.")
    else:
        res = await db.execute(
            update(CustomerWallet)
            .where(CustomerWallet.id == wallet.id)
            .values(
                balance=CustomerWallet.balance + delta,
                total_credited=CustomerWallet.total_credited + delta,
            )
            .returning(CustomerWallet.balance)
        )
        new_balance = res.scalar_one()

    actor_name = ""
    actor_id: UUID | None = None
    if actor is not None:
        actor_id = actor.id
        actor_name = (actor.full_name or actor.email or "").strip()[:160]

    tx = CustomerWalletTransaction(
        wallet_id=wallet.id,
        user_id=user_id,
        entry_type=entry_type.value,
        amount=delta,
        balance_after=int(new_balance),
        order_id=order_id,
        order_number=order_number[:40],
        actor_id=actor_id,
        actor_name=actor_name,
        note=note.strip()[:300],
    )
    db.add(tx)
    await db.flush()
    if commit:
        await db.commit()
    await db.refresh(wallet)
    await db.refresh(tx)
    return wallet, tx


async def refund_order_wallet_if_applicable(
    db: AsyncSession,
    *,
    user_id: UUID | None,
    order_id: UUID,
    order_number: str,
    wallet_amount_used: int,
    reason: str,
    actor: User | None = None,
) -> bool:
    """Idempotently refund the wallet-paid portion of a cancelled/returned order.

    Does not commit (caller commits inside the status transition transaction).
    """
    if user_id is None or wallet_amount_used <= 0:
        return False
    existing = await db.scalar(
        select(CustomerWalletTransaction.id).where(
            CustomerWalletTransaction.order_id == order_id,
            CustomerWalletTransaction.entry_type == CustomerWalletEntryType.REFUND.value,
        )
    )
    if existing is not None:
        return False
    await apply_delta(
        db,
        user_id=user_id,
        delta=wallet_amount_used,
        entry_type=CustomerWalletEntryType.REFUND,
        order_id=order_id,
        order_number=order_number,
        actor=actor,
        note=reason or f"Refund for order {order_number}",
        commit=False,
    )
    return True


async def _transactions_page(
    db: AsyncSession, user_id: UUID, *, page: int = 1, page_size: int = 20
) -> CustomerWalletTransactionsPage:
    safe_page = max(page, 1)
    safe_size = min(max(page_size, 1), 100)
    total = int(
        await db.scalar(
            select(func.count())
            .select_from(CustomerWalletTransaction)
            .where(CustomerWalletTransaction.user_id == user_id)
        )
        or 0
    )
    rows = (
        await db.scalars(
            select(CustomerWalletTransaction)
            .where(CustomerWalletTransaction.user_id == user_id)
            .order_by(
                desc(CustomerWalletTransaction.created_at),
                desc(CustomerWalletTransaction.id),
            )
            .offset((safe_page - 1) * safe_size)
            .limit(safe_size)
        )
    ).all()
    return CustomerWalletTransactionsPage(
        items=[
            CustomerWalletTransactionRead(
                id=r.id,
                entry_type=r.entry_type,
                amount=r.amount,
                balance_after=r.balance_after,
                order_id=r.order_id,
                order_number=r.order_number,
                actor_name=r.actor_name,
                note=r.note,
                created_at=r.created_at,
            )
            for r in rows
        ],
        total=total,
        page=safe_page,
        page_size=safe_size,
        pages=max(1, math.ceil(total / safe_size)) if total > 0 else 1,
    )


async def get_customer_wallet(
    db: AsyncSession, user_id: UUID, *, page: int = 1, page_size: int = 20
) -> CustomerWalletRead:
    wallet = await db.scalar(select(CustomerWallet).where(CustomerWallet.user_id == user_id))
    tx_page = await _transactions_page(db, user_id, page=page, page_size=page_size)
    return CustomerWalletRead(
        balance=wallet.balance if wallet else 0,
        total_credited=wallet.total_credited if wallet else 0,
        total_debited=wallet.total_debited if wallet else 0,
        transactions=tx_page,
    )


async def get_admin_customer_wallet(
    db: AsyncSession, user_id: UUID, *, page: int = 1, page_size: int = 20
) -> AdminCustomerWalletRead:
    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise NotFoundError("Customer not found.")
    w = await get_customer_wallet(db, user.id, page=page, page_size=page_size)
    return AdminCustomerWalletRead(
        user_id=user.id,
        customer_name=(user.full_name or user.email or user.phone or "Customer").strip(),
        phone=user.phone or "",
        email=user.email or "",
        balance=w.balance,
        total_credited=w.total_credited,
        total_debited=w.total_debited,
        transactions=w.transactions,
    )


async def get_admin_customer_wallet_by_phone(
    db: AsyncSession, phone: str, *, page: int = 1, page_size: int = 20
) -> AdminCustomerWalletRead:
    from app.services.customer_auth_service import normalize_bd_phone

    norm = normalize_bd_phone(phone) or phone.strip()
    user = await db.scalar(select(User).where(User.phone == norm))
    if user is None:
        raise NotFoundError("No registered customer account found for this phone number.")
    return await get_admin_customer_wallet(db, user.id, page=page, page_size=page_size)


async def admin_adjust_customer_wallet(
    db: AsyncSession,
    *,
    user_id: UUID,
    payload: AdminWalletAdjustmentWrite,
    actor: User,
) -> AdminCustomerWalletRead:
    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise NotFoundError("Customer not found.")
    delta = payload.amount if payload.direction == "credit" else -payload.amount
    await apply_delta(
        db,
        user_id=user.id,
        delta=delta,
        entry_type=CustomerWalletEntryType.ADMIN_ADJUSTMENT,
        actor=actor,
        note=payload.reason,
        commit=True,
    )
    return await get_admin_customer_wallet(db, user.id)
