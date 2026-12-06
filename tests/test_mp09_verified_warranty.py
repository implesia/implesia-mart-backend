"""Tests for Phase 9 (F4): Verified badge, warranty terms, and warranty claim workflow."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.order import Order, OrderItem, OrderStatus
from app.models.product import Product
from app.models.user import User, UserRole
from tests.conftest import TEST_PASSWORD


async def _seed_admin_partner_and_order(
    db: AsyncSession,
    *,
    delivered_days_ago: int | None = 5,
    order_status: str = OrderStatus.DELIVERED.value,
) -> dict[str, str]:
    uid = uuid.uuid4().hex[:6]
    admin_email = f"admin-w-{uid}@example.com"
    partner_email = f"partner-w-{uid}@example.com"
    slug = f"w-shop-{uid}"
    order_no = f"IM-WAR-{uid.upper()}"

    admin = User(
        email=admin_email,
        full_name="Admin Warranty",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.SUPERADMIN.value,
        is_active=True,
    )
    partner = User(
        email=partner_email,
        full_name="Partner Warranty",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add_all([admin, partner])
    await db.flush()

    profile = DropshipperProfile(
        user_id=partner.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_name="Warranty Tech",
        shop_slug=slug,
        shop_phone="01700000099",
        available_balance=0,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=partner.id,
        profile_id=profile.id,
        slug=slug,
        is_published=True,
        brand_config={"shop_name": "Warranty Tech", "phone": "01700000099"},
    )
    db.add(store)
    await db.flush()

    product = Product(
        slug=f"smart-watch-{uid}",
        title="Smart Watch X1",
        price=2500,
        status="available",
        published=True,
        allow_dropshipping=True,
        dropship_price=1600,
        min_sell_price=2000,
        content={},
    )
    db.add(product)
    await db.flush()

    db.add(
        DropshipperStoreProduct(
            store_id=store.id,
            product_id=product.id,
            selling_price=2400,
            is_active=True,
        )
    )

    delivered_at = (
        datetime.now(UTC) - timedelta(days=delivered_days_ago)
        if delivered_days_ago is not None
        else None
    )
    order = Order(
        number=order_no,
        source="direct",
        status=order_status,
        customer_name="Karim Uddin",
        phone="01711223344",
        district="Dhaka",
        area="Banani",
        address="Road 11",
        delivery_zone="inside_dhaka",
        subtotal=2400,
        shipping=70,
        total=2470,
        delivered_at=delivered_at,
        dropshipper_id=partner.id,
        dropship_wholesale_total=1600,
        dropship_profit_amount=800,
    )
    db.add(order)
    await db.flush()

    item = OrderItem(
        order_id=order.id,
        product_id=product.id,
        title=product.title,
        slug=product.slug,
        unit_price=2400,
        quantity=1,
        line_total=2400,
    )
    db.add(item)
    await db.commit()

    return {
        "admin_email": admin_email,
        "partner_email": partner_email,
        "slug": slug,
        "product_id": str(product.id),
        "product_slug": product.slug,
        "order_number": order_no,
        "order_item_id": str(item.id),
    }


@pytest.mark.asyncio
async def test_verified_badge_warranty_terms_and_claim_lifecycle(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    seed = await _seed_admin_partner_and_order(db_session, delivered_days_ago=5)

    # Admin login
    r_adm = await client.post(
        "/api/v1/auth/login",
        json={"email": seed["admin_email"], "password": TEST_PASSWORD},
    )
    assert r_adm.status_code == 200
    admin_hdr = {"Authorization": f"Bearer {r_adm.json()['access_token']}"}

    # Partner login
    r_prt = await client.post(
        "/api/v1/customer/auth/login",
        json={"identifier": seed["partner_email"], "password": TEST_PASSWORD},
    )
    assert r_prt.status_code == 200
    partner_hdr = {"Authorization": f"Bearer {r_prt.json()['access_token']}"}

    # 1. Unverified product without warranty cannot be claimed
    r_no_w = await client.post(
        f"/api/v1/public/stores/{seed['slug']}/warranty-claims",
        json={
            "order_number": seed["order_number"],
            "phone": "01711223344",
            "order_item_id": seed["order_item_id"],
            "quantity": 1,
            "description": "Screen stopped turning on after charging.",
        },
    )
    assert r_no_w.status_code == 422

    # 2. Admin sets Verified badge + 6-month replacement warranty
    r_patch = await client.patch(
        f"/api/v1/admin/products/{seed['product_id']}/verification-warranty",
        headers=admin_hdr,
        json={
            "is_verified": True,
            "verified_checklist": {
                "product_tested": True,
                "supplier_checked": True,
                "sourcing_confirmed": True,
            },
            "warranty_months": 6,
            "warranty_type": "replacement",
            "warranty_covered_bn": "ব্যাটারি ও ডিসপ্লে সমস্যা",
            "warranty_excluded_bn": "পানিতে ভিজলে বা ভেঙে গেলে প্রযোজ্য নয়",
        },
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["is_verified"] is True
    assert "6 মাসের রিপ্লেসমেন্ট ওয়ারেন্টি" in r_patch.json()["warranty_summary"]

    # 3. Public store product shows neutral verified label & warranty summary
    r_pub = await client.get(
        f"/api/v1/public/stores/{seed['slug']}/products/{seed['product_slug']}"
    )
    assert r_pub.status_code == 200
    p_data = r_pub.json()
    assert p_data["is_verified"] is True
    assert p_data["verified_label"] == "যাচাইকৃত পণ্য"
    assert "6 মাসের রিপ্লেসমেন্ট" in p_data["warranty_summary"]

    # 4. Customer submits valid warranty claim
    r_claim = await client.post(
        f"/api/v1/public/stores/{seed['slug']}/warranty-claims",
        json={
            "order_number": seed["order_number"],
            "phone": "01711223344",
            "order_item_id": seed["order_item_id"],
            "quantity": 1,
            "description": "Device stopped charging after 3 days of normal use.",
            "proof_keys": ["private/warranty/photo1.jpg"],
        },
    )
    assert r_claim.status_code == 201
    claim_no = r_claim.json()["claim_number"]
    assert r_claim.json()["status"] == "pending"

    # 5. Duplicate active claim is rejected with 409
    r_dup = await client.post(
        f"/api/v1/public/stores/{seed['slug']}/warranty-claims",
        json={
            "order_number": seed["order_number"],
            "phone": "01711223344",
            "order_item_id": seed["order_item_id"],
            "quantity": 1,
            "description": "Duplicate submission for the same item.",
        },
    )
    assert r_dup.status_code == 409

    # 6. Partner sees claim in inbox and forwards with note
    r_inbox = await client.get("/api/v1/dropshipper/warranty-claims", headers=partner_hdr)
    assert r_inbox.status_code == 200
    assert r_inbox.json()["total"] == 1
    claim_id = r_inbox.json()["items"][0]["id"]

    r_fwd = await client.post(
        f"/api/v1/dropshipper/warranty-claims/{claim_id}/forward",
        headers=partner_hdr,
        json={"partner_note": "Customer sent video proof on WhatsApp."},
    )
    assert r_fwd.status_code == 200
    assert r_fwd.json()["partner_forwarded_at"] is not None

    # 7. Admin rejects without reason -> 422; then approves replacement -> 200
    r_bad_rej = await client.patch(
        f"/api/v1/admin/warranty-claims/{claim_id}/decision",
        headers=admin_hdr,
        json={"status": "rejected", "rejection_reason": ""},
    )
    assert r_bad_rej.status_code == 422

    r_ok = await client.patch(
        f"/api/v1/admin/warranty-claims/{claim_id}/decision",
        headers=admin_hdr,
        json={"status": "approved_replace", "admin_note": "Dispatch replacement unit."},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "approved_replace"

    # 8. Customer status lookup shows Bangla approved status (no internal admin_note leaked)
    r_st = await client.post(
        f"/api/v1/public/stores/{seed['slug']}/warranty-claims/status",
        json={"order_number": seed["order_number"], "phone": "01711223344"},
    )
    assert r_st.status_code == 200
    assert r_st.json()[0]["claim_number"] == claim_no
    assert r_st.json()[0]["status_label_bn"] == "রিপ্লেসমেন্ট অনুমোদিত"
    assert "admin_note" not in r_st.text

    # 9. Admin claim-rate report returns supplier-free aggregate
    r_rep = await client.get("/api/v1/admin/warranty-claims/report", headers=admin_hdr)
    assert r_rep.status_code == 200
    rows = [row for row in r_rep.json() if row["product_id"] == seed["product_id"]]
    assert len(rows) == 1
    assert rows[0]["claim_count"] == 1
    assert rows[0]["delivered_units"] == 1
    assert rows[0]["claim_rate_pct"] == 100.0
