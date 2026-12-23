"""Tests for Product SKU, universal/legacy spec groups, suggested price & partner notes."""

from __future__ import annotations

import importlib.util
import json
import pathlib
from decimal import Decimal

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.dropshipping_service import compute_default_catalog_selling_price
from tests.test_dropshipper_catalog_and_store_products import _create_approved_dropshipper
from tests.test_products import _create


def _load_migration_0157():
    path = (
        pathlib.Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0157_product_sku_and_dropship_suggested_price.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0157", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0157_upgrade_and_downgrade_sqlite() -> None:
    """Migration 0157 adds sku, dropship_suggested_price, dropship_notes + unique index cleanly."""
    mod = _load_migration_0157()
    assert mod.revision == "0157"
    assert mod.down_revision == "0156"

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE products (id TEXT PRIMARY KEY, slug TEXT NOT NULL, price INTEGER)"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
            # Idempotent re-run
            mod.upgrade()

        insp = sa.inspect(conn)
        cols = {c["name"] for c in insp.get_columns("products")}
        assert {"sku", "dropship_suggested_price", "dropship_notes"}.issubset(cols)
        idx_rows = conn.execute(
            sa.text(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='products'"
            )
        ).scalars().all()
        assert "uq_products_sku_lower" in idx_rows

        with Operations.context(ctx):
            mod.downgrade()

        insp_after = sa.inspect(conn)
        cols_after = {c["name"] for c in insp_after.get_columns("products")}
        assert "sku" not in cols_after
        assert "dropship_suggested_price" not in cols_after
        assert "dropship_notes" not in cols_after
        idx_after = conn.execute(
            sa.text(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='products'"
            )
        ).scalars().all()
        assert "uq_products_sku_lower" not in idx_after


async def test_product_sku_create_update_uniqueness_and_public_exposure(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    p1 = await _create(
        client,
        auth_headers,
        title="SKU Product One",
        price=1500,
        sku="IMP-WATCH-01",
    )
    assert p1["sku"] == "IMP-WATCH-01"

    # Case-insensitive duplicate SKU rejected on create
    dup_res = await client.post(
        "/api/v1/admin/products",
        headers=auth_headers,
        data={
            "payload": json.dumps(
                {
                    "title": "SKU Product Dup",
                    "category": "gadgets",
                    "price": 1500,
                    "weight_grams": 200,
                    "published": False,
                    "sku": "imp-watch-01",
                }
            )
        },
    )
    assert dup_res.status_code == 409, dup_res.text

    # Multiple products with NULL / blank SKU are allowed
    p2 = await _create(client, auth_headers, title="No SKU One", price=900, sku="")
    p3 = await _create(client, auth_headers, title="No SKU Two", price=950, sku=None)
    assert p2["sku"] is None
    assert p3["sku"] is None

    # Updating p2 to duplicate p1 SKU fails with 409
    upd_dup = await client.patch(
        f"/api/v1/admin/products/{p2['id']}",
        headers=auth_headers,
        data={"payload": json.dumps({"sku": "imp-watch-01"})},
    )
    assert upd_dup.status_code == 409, upd_dup.text

    # Updating p2 to a unique SKU succeeds
    upd_ok = await client.patch(
        f"/api/v1/admin/products/{p2['id']}",
        headers=auth_headers,
        data={"payload": json.dumps({"sku": "IMP-WATCH-02"})},
    )
    assert upd_ok.status_code == 200, upd_ok.text
    assert upd_ok.json()["sku"] == "IMP-WATCH-02"

    # Public retail detail exposes sku, never dropship_notes or dropship_suggested_price
    pub_res = await client.get(f"/api/v1/products/{p1['id']}")
    assert pub_res.status_code == 200, pub_res.text
    pub_data = pub_res.json()
    assert pub_data["sku"] == "IMP-WATCH-01"
    assert "dropship_notes" not in pub_data
    assert "dropship_suggested_price" not in pub_data


async def test_dropship_suggested_price_bounds_and_catalog_precedence(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Unit test: dropship_suggested_price takes precedence over suggested_retail
    default_sell, min_prof, fees, profit = compute_default_catalog_selling_price(
        800,
        suggested_retail=1200,
        dropship_suggested_price=1450,
        min_sell_price=950,
        platform_fee_percent=Decimal("0"),
        packaging_fee_flat=20,
    )
    assert default_sell == 1450
    assert min_prof == 820
    assert fees == 20
    assert profit == 630

    # Fallback when dropship_suggested_price is None
    fallback_sell, _, _, _ = compute_default_catalog_selling_price(
        800,
        suggested_retail=1200,
        dropship_suggested_price=None,
        min_sell_price=950,
        platform_fee_percent=Decimal("0"),
        packaging_fee_flat=20,
    )
    assert fallback_sell == 1200

    # Validation: suggested < dropship_price rejected on create
    bad_low = await client.post(
        "/api/v1/admin/products",
        headers=auth_headers,
        data={
            "payload": json.dumps(
                {
                    "title": "Bad Suggested Low",
                    "category": "gadgets",
                    "price": 1200,
                    "weight_grams": 200,
                    "allow_dropshipping": True,
                    "dropship_price": 800,
                    "dropship_suggested_price": 750,
                }
            )
        },
    )
    assert bad_low.status_code in (400, 422), bad_low.text

    # Validation: suggested < min_sell_price or > max_sell_price rejected on create
    bad_min = await client.post(
        "/api/v1/admin/products",
        headers=auth_headers,
        data={
            "payload": json.dumps(
                {
                    "title": "Bad Suggested Min",
                    "category": "gadgets",
                    "price": 1200,
                    "weight_grams": 200,
                    "allow_dropshipping": True,
                    "dropship_price": 800,
                    "min_sell_price": 1000,
                    "max_sell_price": 1600,
                    "dropship_suggested_price": 950,
                }
            )
        },
    )
    assert bad_min.status_code in (400, 422), bad_min.text

    bad_max = await client.post(
        "/api/v1/admin/products",
        headers=auth_headers,
        data={
            "payload": json.dumps(
                {
                    "title": "Bad Suggested Max",
                    "category": "gadgets",
                    "price": 1200,
                    "weight_grams": 200,
                    "allow_dropshipping": True,
                    "dropship_price": 800,
                    "min_sell_price": 1000,
                    "max_sell_price": 1600,
                    "dropship_suggested_price": 1700,
                }
            )
        },
    )
    assert bad_max.status_code in (400, 422), bad_max.text

    # Valid dropship product with sku, dropship_suggested_price & dropship_notes
    created = await _create(
        client,
        auth_headers,
        title="Partner Tip Gadget",
        price=1250,
        sku="IMP-TIP-99",
        allow_dropshipping=True,
        dropship_price=800,
        dropship_suggested_price=1490,
        dropship_notes="Highlight 6-month replacement warranty in Facebook ads.",
        min_sell_price=1000,
        max_sell_price=1800,
    )
    assert created["dropship_suggested_price"] == 1490
    assert created["dropship_notes"] == "Highlight 6-month replacement warranty in Facebook ads."

    # Update bounds check rejects suggested > existing max_sell_price
    upd_bad = await client.patch(
        f"/api/v1/admin/products/{created['id']}",
        headers=auth_headers,
        data={"payload": json.dumps({"dropship_suggested_price": 1900})},
    )
    assert upd_bad.status_code in (400, 422), upd_bad.text

    # Public retail endpoint hides dropship_notes & dropship_suggested_price
    pub = await client.get(f"/api/v1/products/{created['id']}")
    assert pub.status_code == 200
    assert pub.json()["sku"] == "IMP-TIP-99"
    assert "dropship_notes" not in pub.json()
    assert "dropship_suggested_price" not in pub.json()

    # Approved dropshipper catalog list & detail expose sku, suggested price, and notes
    _, ds_headers = await _create_approved_dropshipper(
        client,
        db_session,
        phone="01711223344",
        shop_slug="tip-partner-shop",
    )
    expected_note = "Highlight 6-month replacement warranty in Facebook ads."
    cat_list = await client.get("/api/v1/dropshipper/catalog", headers=ds_headers)
    assert cat_list.status_code == 200, cat_list.text
    matched = [i for i in cat_list.json()["items"] if i["id"] == created["id"]]
    assert len(matched) == 1
    assert matched[0]["sku"] == "IMP-TIP-99"
    assert matched[0]["dropship_suggested_price"] == 1490
    assert matched[0]["suggested_retail_price"] == 1490
    assert matched[0]["default_selling_price"] == 1490
    assert matched[0]["dropship_notes"] == expected_note

    cat_detail = await client.get(
        f"/api/v1/dropshipper/catalog/{created['id']}", headers=ds_headers
    )
    assert cat_detail.status_code == 200, cat_detail.text
    detail_json = cat_detail.json()
    assert detail_json["sku"] == "IMP-TIP-99"
    assert detail_json["dropship_suggested_price"] == 1490
    assert detail_json["default_selling_price"] == 1490
    assert detail_json["dropship_notes"] == expected_note


async def test_universal_and_legacy_spec_groups_backward_compatible(
    client: AsyncClient,
    auth_headers: dict[str, str],
) -> None:
    specs = [
        {"label": "Brand", "value": "Implesia", "group": "general"},
        {"label": "Warranty", "value": "12 Months", "group": "warranty"},
        {"label": "Legacy Fabric", "value": "Cotton", "group": "fabric"},
        {"label": "Legacy Stitching", "value": "Double", "group": "construction"},
        {"label": "Legacy Custom", "value": "Logo", "group": "customization"},
        {"label": "Legacy Delivery", "value": "2 Days", "group": "timeline"},
    ]
    created = await _create(
        client,
        auth_headers,
        title="Universal & Legacy Specs Product",
        price=1100,
        content={"specs": specs},
    )
    returned_groups = [s["group"] for s in created["content"]["specs"]]
    assert returned_groups == [
        "general",
        "warranty",
        "fabric",
        "construction",
        "customization",
        "timeline",
    ]
