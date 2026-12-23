"""Phase 10A tests: owner Live Preview returns draft while public store stays published."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.user import User, UserRole
from app.services import dropshipper_store_service, storefront_engine_service


@pytest.mark.asyncio
async def test_preview_my_store_returns_current_draft_without_affecting_public_store(
    db_session: AsyncSession,
) -> None:
    user = User(
        id=uuid.uuid4(),
        email=f"p10a-{uuid.uuid4().hex[:8]}@example.com",
        phone=f"017{uuid.uuid4().int % 100000000:08d}",
        full_name="Phase 10A Partner",
        password_hash="not-a-real-hash",
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    profile = DropshipperProfile(
        id=uuid.uuid4(),
        user_id=user.id,
        status=DropshipperStatus.APPROVED.value,
        shop_slug=f"p10a-shop-{uuid.uuid4().hex[:6]}",
        shop_name="Phase 10A Shop",
        shop_phone="01711114444",
        payout_account_number="01711114444",
    )
    db_session.add(profile)
    await db_session.commit()

    # Provision partner store, load draft, and publish initial version
    await dropshipper_store_service.get_my_store(db_session, user)
    draft = await storefront_engine_service.get_draft(db_session, user)
    await storefront_engine_service.publish_draft(db_session, user, note="Initial publish")

    # Save a draft-only notice bar edit without publishing
    draft2 = await storefront_engine_service.get_draft(db_session, user)
    home = next(p for p in draft2.pages if p.page_key == "home")
    updated_pages = []
    for idx, p in enumerate(draft2.pages):
        secs = list(p.sections)
        if p.page_key == home.page_key:
            secs.insert(
                0,
                {
                    "id": "p10a_notice",
                    "type": "announcement_bar",
                    "variant": "accent",
                    "enabled": True,
                    "settings": {"text": "Draft Only Notice 10A"},
                    "blocks": [],
                },
            )
        updated_pages.append(
            storefront_engine_service.StorePageInput(
                page_key=p.page_key,
                page_type=p.page_type,
                path=p.path,
                title=p.title,
                enabled=p.enabled,
                sort_order=idx,
                seo_config=p.seo_config,
                sections=secs,
            )
        )
    await storefront_engine_service.save_draft(
        db_session,
        user,
        storefront_engine_service.DraftSaveRequest(pages=updated_pages),
    )

    # Owner preview MUST include the unpublished draft version with the new notice bar
    preview = await dropshipper_store_service.preview_my_store(db_session, user)
    assert preview.published_version is not None
    preview_home = next(
        p for p in preview.published_version["pages"] if p["page_key"] == "home"
    )
    assert any(
        s.get("id") == "p10a_notice"
        and s.get("settings", {}).get("text") == "Draft Only Notice 10A"
        for s in preview_home["sections"]
    )

    # Public storefront MUST NOT include the unpublished draft notice bar
    public_store = await dropshipper_store_service.public_get_store(
        db_session, profile.shop_slug
    )
    assert public_store.published_version is not None
    pub_home = next(
        p for p in public_store.published_version["pages"] if p["page_key"] == "home"
    )
    assert not any(s.get("id") == "p10a_notice" for s in pub_home["sections"])
    assert draft.template_key == preview.published_version["template_key"]
