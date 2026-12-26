"""Service layer for registered customer multi-address book."""

from __future__ import annotations

import uuid

from sqlalchemy import desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, UnprocessableError
from app.models.customer_address import CustomerAddress
from app.models.user import User
from app.schemas.customer import (
    CustomerAddressCreate,
    CustomerAddressList,
    CustomerAddressRead,
    CustomerAddressUpdate,
)

MAX_ADDRESSES_PER_CUSTOMER = 15


def _read(row: CustomerAddress) -> CustomerAddressRead:
    return CustomerAddressRead(
        id=row.id,
        label=row.label,
        recipient_name=row.recipient_name,
        phone=row.phone,
        district=row.district,
        area=row.area,
        address=row.address,
        is_default=bool(row.is_default),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _sync_user_default_address(
    db: AsyncSession, user: User, addr: CustomerAddress | None
) -> None:
    """Keep legacy User.district/area/address columns in sync with default address."""
    if addr is None:
        return
    user.district = addr.district or None
    user.area = addr.area or None
    user.address = addr.address or None
    db.add(user)


async def _maybe_seed_from_legacy(db: AsyncSession, user: User) -> list[CustomerAddress]:
    rows = list(
        (
            await db.scalars(
                select(CustomerAddress)
                .where(CustomerAddress.user_id == user.id)
                .order_by(desc(CustomerAddress.is_default), desc(CustomerAddress.updated_at))
            )
        ).all()
    )
    if rows:
        return rows
    legacy_address = (user.address or "").strip()
    legacy_district = (user.district or "").strip()
    legacy_area = (user.area or "").strip()
    if not (legacy_address or legacy_district or legacy_area):
        return []
    seeded = CustomerAddress(
        user_id=user.id,
        label="Home",
        recipient_name=(user.full_name or "").strip(),
        phone=(user.phone or "").strip(),
        district=legacy_district,
        area=legacy_area,
        address=legacy_address,
        is_default=True,
    )
    db.add(seeded)
    await db.commit()
    await db.refresh(seeded)
    return [seeded]


async def list_addresses(db: AsyncSession, user: User) -> CustomerAddressList:
    rows = await _maybe_seed_from_legacy(db, user)
    return CustomerAddressList(items=[_read(r) for r in rows])


async def create_address(
    db: AsyncSession, user: User, payload: CustomerAddressCreate
) -> CustomerAddressRead:
    existing = await _maybe_seed_from_legacy(db, user)
    if len(existing) >= MAX_ADDRESSES_PER_CUSTOMER:
        raise UnprocessableError(
            f"You can save at most {MAX_ADDRESSES_PER_CUSTOMER} addresses.",
            code="address_limit_reached",
            message_bn=f"সর্বোচ্চ {MAX_ADDRESSES_PER_CUSTOMER}টি ঠিকানা সংরক্ষণ করা যাবে।",
        )
    make_default = payload.is_default or len(existing) == 0
    if make_default and existing:
        await db.execute(
            update(CustomerAddress)
            .where(CustomerAddress.user_id == user.id)
            .values(is_default=False)
        )
    row = CustomerAddress(
        user_id=user.id,
        label=payload.label,
        recipient_name=payload.recipient_name or (user.full_name or "").strip(),
        phone=payload.phone or (user.phone or "").strip(),
        district=payload.district,
        area=payload.area,
        address=payload.address,
        is_default=make_default,
    )
    db.add(row)
    if make_default:
        await _sync_user_default_address(db, user, row)
    await db.commit()
    await db.refresh(row)
    return _read(row)


async def update_address(
    db: AsyncSession,
    user: User,
    address_id: uuid.UUID,
    payload: CustomerAddressUpdate,
) -> CustomerAddressRead:
    row = await db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.id == address_id, CustomerAddress.user_id == user.id
        )
    )
    if row is None:
        raise NotFoundError("Address not found")
    sent = payload.model_fields_set
    if "label" in sent and payload.label is not None:
        row.label = payload.label
    if "recipient_name" in sent and payload.recipient_name is not None:
        row.recipient_name = payload.recipient_name
    if "phone" in sent and payload.phone is not None:
        row.phone = payload.phone
    if "district" in sent and payload.district is not None:
        row.district = payload.district
    if "area" in sent and payload.area is not None:
        row.area = payload.area
    if "address" in sent and payload.address is not None:
        row.address = payload.address
    if "is_default" in sent and payload.is_default is True:
        await db.execute(
            update(CustomerAddress)
            .where(CustomerAddress.user_id == user.id, CustomerAddress.id != row.id)
            .values(is_default=False)
        )
        row.is_default = True
    if row.is_default:
        await _sync_user_default_address(db, user, row)
    await db.commit()
    await db.refresh(row)
    return _read(row)


async def set_default_address(
    db: AsyncSession, user: User, address_id: uuid.UUID
) -> CustomerAddressRead:
    row = await db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.id == address_id, CustomerAddress.user_id == user.id
        )
    )
    if row is None:
        raise NotFoundError("Address not found")
    await db.execute(
        update(CustomerAddress)
        .where(CustomerAddress.user_id == user.id, CustomerAddress.id != row.id)
        .values(is_default=False)
    )
    row.is_default = True
    await _sync_user_default_address(db, user, row)
    await db.commit()
    await db.refresh(row)
    return _read(row)


async def delete_address(db: AsyncSession, user: User, address_id: uuid.UUID) -> None:
    row = await db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.id == address_id, CustomerAddress.user_id == user.id
        )
    )
    if row is None:
        raise NotFoundError("Address not found")
    was_default = bool(row.is_default)
    await db.delete(row)
    await db.flush()
    if was_default:
        replacement = await db.scalar(
            select(CustomerAddress)
            .where(CustomerAddress.user_id == user.id)
            .order_by(desc(CustomerAddress.updated_at))
            .limit(1)
        )
        if replacement is not None:
            replacement.is_default = True
            await _sync_user_default_address(db, user, replacement)
    await db.commit()
