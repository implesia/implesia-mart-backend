"""Phase 9C tests: compare_at_price (MRP) validation on store product import & update."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnprocessableError
from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.dropshipper_store import (
    DropshipperStoreProductImportItem,
    DropshipperStoreProductImportRequest,
    DropshipperStoreProductUpdate,
)
from app.services import dropshipper_store_service


async def _seed_partner_and_product(db: AsyncSession) -> tuple[User, Product]:
    user = User(
        id=uuid.uuid4(),
        email=f"p9c-{uuid.uuid4().hex[:8]}@example.com",
        phone=f"017{uuid.uuid4().int % 100000000:08d}",
        full_name="Phase 9C Partner",
        password_hash="not-a-real-hash",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        id=uuid.uuid4(),
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"p9c-shop-{uuid.uuid4().hex[:6]}",
        shop_name="Phase 9C Shop",
        shop_phone="01711113333",
        payout_account_number="01711113333",
    )
    product = Product(
        id=uuid.uuid4(),
        slug=f"p9c-earbuds-{uuid.uuid4().hex[:6]}",
        title="Phase 9C Earbuds",
        subtitle="Wireless",
        price=1200,
        allow_dropshipping=True,
        dropship_price=700,
        min_sell_price=800,
        max_sell_price=2000,
        status="available",
        published=True,
        content={},
    )
    db.add_all([profile, product])
    await db.commit()
    return user, product


def test_import_schema_rejects_compare_at_below_selling_price() -> None:
    with pytest.raises(ValidationError):
        DropshipperStoreProductImportItem(
            product_id=uuid.uuid4(),
            selling_price=1200,
            compare_at_price=1000,
        )


@pytest.mark.asyncio
async def test_import_and_update_store_product_compare_at_price(db_session: AsyncSession) -> None:
    user, product = await _seed_partner_and_product(db_session)

    imported = await dropshipper_store_service.import_my_store_products(
        db_session,
        user,
        DropshipperStoreProductImportRequest(
            items=[
                DropshipperStoreProductImportItem(
                    product_id=product.id,
                    selling_price=1100,
                    compare_at_price=1450,
                )
            ]
        ),
    )
    assert imported.total == 1
    sp = imported.items[0]
    assert sp.selling_price == 1100
    assert sp.compare_at_price == 1450

    # Updating compare_at_price below selling_price raises UnprocessableError
    with pytest.raises(UnprocessableError) as exc_info:
        await dropshipper_store_service.update_my_store_product(
            db_session,
            user,
            sp.id,
            DropshipperStoreProductUpdate(compare_at_price=950),
        )
    assert exc_info.value.code == "compare_at_below_selling_price"

    # Valid update raises both selling_price and compare_at_price
    updated = await dropshipper_store_service.update_my_store_product(
        db_session,
        user,
        sp.id,
        DropshipperStoreProductUpdate(selling_price=1250, compare_at_price=1600),
    )
    assert updated.selling_price == 1250
    assert updated.compare_at_price == 1600
