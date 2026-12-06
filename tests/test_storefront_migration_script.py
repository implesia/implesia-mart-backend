"""Tests for scripts.migrate_storefront_pages_and_links."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.dropshipper_store import DropshipperStore
from app.models.dropshipping import DropshipperProfile, DropshipperStatus, DropshipperTier
from app.models.storefront_engine import StorePage, StorePageType, StoreVersion
from app.models.user import User, UserRole
from scripts.migrate_storefront_pages_and_links import (
    DEFAULT_PAGES,
    convert_legacy_hash_link,
    plain_text_to_verbatim_html,
    run,
    validate_page_type,
)
from tests.conftest import TEST_PASSWORD


def test_convert_legacy_hash_link_known() -> None:
    assert convert_legacy_hash_link("#about") == {
        "kind": "page_ref",
        "value": "/about",
        "label": "",
    }
    assert convert_legacy_hash_link("#faq") == {
        "kind": "page_ref",
        "value": "/faqs",
        "label": "",
    }
    assert convert_legacy_hash_link("#FAQS") == {
        "kind": "page_ref",
        "value": "/faqs",
        "label": "",
    }


def test_convert_legacy_hash_link_unknown() -> None:
    assert convert_legacy_hash_link("#unknown") is None
    assert convert_legacy_hash_link("/products") is None
    assert convert_legacy_hash_link("") is None


def test_plain_text_to_verbatim_html() -> None:
    assert plain_text_to_verbatim_html("Hello world") == "<p>Hello world</p>"
    assert plain_text_to_verbatim_html("Line 1\nLine 2") == "<p>Line 1</p><p>Line 2</p>"
    escaped = plain_text_to_verbatim_html("<script>alert('xss')</script>")
    assert "&lt;script&gt;" in escaped
    assert plain_text_to_verbatim_html("   ") == ""


def test_default_pages_use_constraint_values() -> None:
    allowed = {member.value for member in StorePageType}
    page_types = {ptype for _key, _path, _title, ptype in DEFAULT_PAGES}
    assert page_types <= allowed
    assert "faq" not in page_types
    faqs = next(spec for spec in DEFAULT_PAGES if spec[0] == "faqs")
    assert faqs[3] == StorePageType.CUSTOM.value


def test_model_check_matches_enum() -> None:
    checks = [constraint for constraint in StorePage.__table__.constraints if constraint.name]
    page_type_checks = [
        constraint
        for constraint in checks
        if "page_type" in str(getattr(constraint, "sqltext", ""))
    ]
    assert page_type_checks, "store_pages is missing its page_type check constraint"
    sql = " ".join(str(constraint.sqltext) for constraint in page_type_checks)
    for member in StorePageType:
        assert f"'{member.value}'" in sql
    assert "'faq'" not in sql


def test_validate_page_type() -> None:
    for member in StorePageType:
        validate_page_type(member.value)
    with pytest.raises(ValueError, match="Invalid page_type 'faq'"):
        validate_page_type("faq")


async def _seed_store(
    db: AsyncSession,
    *,
    pages_config: dict[str, str] | None = None,
    menus_config: dict[str, list[dict[str, str]]] | None = None,
) -> StoreVersion:
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"mig-{uid}@example.com",
        full_name="Migration Partner",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = DropshipperProfile(
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        tier=DropshipperTier.NEW.value,
        shop_name="Migration Shop",
        shop_slug=f"mig-shop-{uid}",
        shop_phone="01700000999",
        available_balance=0,
    )
    db.add(profile)
    await db.flush()

    store = DropshipperStore(
        dropshipper_id=user.id,
        profile_id=profile.id,
        slug=f"mig-shop-{uid}",
        is_published=False,
        pages_config=pages_config or {},
    )
    db.add(store)
    await db.flush()

    version = StoreVersion(
        store_id=store.id,
        status="draft",
        version_number=1,
        template_key="modern_tech",
        style_tokens={},
        header_config={},
        footer_config={},
        menus_config=menus_config or {},
    )
    db.add(version)
    await db.commit()
    return version


@pytest.mark.asyncio
async def test_run_dry_run_no_stores(db_session: AsyncSession) -> None:
    result = await run(apply=False, db=db_session)
    assert result == {
        "stores_scanned": 0,
        "pages_added": 0,
        "links_converted": 0,
        "stores_failed": 0,
    }


@pytest.mark.asyncio
async def test_run_creates_pages_with_custom_faq_type(db_session: AsyncSession) -> None:
    version = await _seed_store(
        db_session,
        pages_config={"about": "About us text", "faqs": "FAQ text"},
    )

    result = await run(apply=True, db=db_session)

    assert result["stores_scanned"] == 1
    assert result["pages_added"] == 4
    assert result["stores_failed"] == 0

    pages = (
        await db_session.scalars(select(StorePage).where(StorePage.version_id == version.id))
    ).all()
    by_key = {page.page_key: page for page in pages}
    assert by_key["about"].page_type == StorePageType.ABOUT.value
    assert by_key["contact"].page_type == StorePageType.CONTACT.value
    assert by_key["faqs"].page_type == StorePageType.CUSTOM.value
    assert by_key["faqs"].path == "/faqs"
    assert by_key["policies"].page_type == StorePageType.POLICY.value
    assert "<p>FAQ text</p>" in by_key["faqs"].sections[0]["settings"]["body_html"]


@pytest.mark.asyncio
async def test_run_is_idempotent(db_session: AsyncSession) -> None:
    version = await _seed_store(db_session, pages_config={"about": "About text"})

    first = await run(apply=True, db=db_session)
    second = await run(apply=True, db=db_session)

    assert first["pages_added"] == 4
    assert second["pages_added"] == 0
    assert second["stores_failed"] == 0
    pages = (
        await db_session.scalars(select(StorePage).where(StorePage.version_id == version.id))
    ).all()
    assert len(pages) == 4


@pytest.mark.asyncio
async def test_run_converts_hash_links(db_session: AsyncSession) -> None:
    version = await _seed_store(
        db_session,
        menus_config={
            "header": [
                {"label": "About", "href": "#about"},
                {"label": "FAQ", "href": "#faq"},
            ],
            "footer": [{"label": "Terms", "href": "#terms"}],
        },
    )

    result = await run(apply=True, db=db_session)

    assert result["links_converted"] == 3
    await db_session.refresh(version)
    header = version.menus_config["header"]
    assert header[0]["href"] == "/about"
    assert header[0]["link"] == {"kind": "page_ref", "value": "/about", "label": ""}
    assert header[1]["href"] == "/faqs"
    assert version.menus_config["footer"][0]["href"] == "/policies"


@pytest.mark.asyncio
async def test_dry_run_does_not_write(db_session: AsyncSession) -> None:
    version = await _seed_store(
        db_session,
        menus_config={"header": [{"label": "About", "href": "#about"}]},
    )

    result = await run(apply=False, db=db_session)

    assert result["pages_added"] == 4
    assert result["links_converted"] == 1
    assert result["stores_failed"] == 0
    pages = (
        await db_session.scalars(select(StorePage).where(StorePage.version_id == version.id))
    ).all()
    assert pages == []
    await db_session.refresh(version)
    assert version.menus_config["header"][0]["href"] == "#about"


@pytest.mark.asyncio
async def test_dry_run_rejects_disallowed_page_type(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = await _seed_store(db_session)
    version_id = version.id
    monkeypatch.setattr(
        "scripts.migrate_storefront_pages_and_links.DEFAULT_PAGES",
        (("faqs", "/faqs", "সাধারণ প্রশ্নোত্তর", "faq"),),
    )

    result = await run(apply=False, db=db_session)

    assert result["stores_scanned"] == 1
    assert result["stores_failed"] == 1
    assert result["pages_added"] == 0
    pages = (
        await db_session.scalars(select(StorePage).where(StorePage.version_id == version_id))
    ).all()
    assert pages == []
