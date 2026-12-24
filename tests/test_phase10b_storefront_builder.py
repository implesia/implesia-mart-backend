"""Phase 10B backend tests: logo sync on update/publish and custom page heading rename sync."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dropshipping import DropshipperProfile, DropshipperStatus
from app.models.user import User, UserRole
from app.schemas.dropshipper_store import DropshipperStoreUpdate, StoreBrandConfig
from app.services import dropshipper_store_service, storefront_engine_service


@pytest.mark.asyncio
async def test_logo_syncs_to_public_store_and_renamed_page_updates_default_heading(
    db_session: AsyncSession,
) -> None:
    user = User(
        id=uuid.uuid4(),
        email=f"p10b-{uuid.uuid4().hex[:8]}@example.com",
        phone=f"017{uuid.uuid4().int % 100000000:08d}",
        full_name="Phase 10B Partner",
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
        shop_slug=f"p10b-shop-{uuid.uuid4().hex[:6]}",
        shop_name="Phase 10B Shop",
        shop_phone="01711115555",
        payout_account_number="01711115555",
    )
    db_session.add(profile)
    await db_session.commit()

    await dropshipper_store_service.get_my_store(db_session, user)

    # 1. Update store logo via brand_config and publish -> public store & profile both have logo
    await dropshipper_store_service.update_my_store(
        db_session,
        user,
        DropshipperStoreUpdate(
            brand_config=StoreBrandConfig(
                shop_name="Phase 10B Shop",
                logo_url="/media/stores/p10b/logo.png",
            )
        ),
    )
    draft = await storefront_engine_service.get_draft(db_session, user)

    # 2. Rename 'about' page title when its first rich_text title matches old title
    about_page = next((p for p in draft.pages if p.page_key == "about"), None)
    assert about_page is not None
    old_title = about_page.title
    updated_pages = []
    for idx, p in enumerate(draft.pages):
        secs = list(p.sections)
        if p.page_key == "about":
            secs = [
                {
                    "id": "about_rt_1",
                    "type": "rich_text",
                    "variant": "default",
                    "enabled": True,
                    "settings": {"title": old_title, "html": "<p>Story</p>"},
                    "blocks": [],
                }
            ]
        updated_pages.append(
            storefront_engine_service.StorePageInput(
                page_key=p.page_key,
                page_type=p.page_type,
                path=p.path,
                title="Our New Brand Story" if p.page_key == "about" else p.title,
                enabled=p.enabled,
                sort_order=idx,
                seo_config=p.seo_config,
                sections=secs,
            )
        )

    saved = await storefront_engine_service.save_draft(
        db_session,
        user,
        storefront_engine_service.DraftSaveRequest(pages=updated_pages),
    )
    saved_about = next(p for p in saved.pages if p.page_key == "about")
    assert saved_about.title == "Our New Brand Story"
    assert saved_about.sections[0]["settings"]["title"] == "Our New Brand Story"

    await storefront_engine_service.publish_draft(db_session, user, note="Phase 10B publish")
    pub = await dropshipper_store_service.public_get_store(db_session, profile.shop_slug)
    assert pub.brand_config.logo_url == "/media/stores/p10b/logo.png"
    assert pub.published_version is not None
    assert pub.published_version["header_config"].get("logo_url") == "/media/stores/p10b/logo.png"
