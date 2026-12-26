from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import CurrentUser, DbSession, no_store, require_module_for_method
from app.schemas.cms_builder import (
    CmsRevisionSummary,
    CustomPageCreate,
    CustomPageDetail,
    CustomPagePublic,
    CustomPageSummary,
    CustomPageWrite,
    HomeLayoutAdminResponse,
    HomeLayoutPublicResponse,
    HomeLayoutWrite,
    PublishNoteRequest,
)
from app.services import cms_builder_service

public_router = APIRouter()
admin_router = APIRouter(
    dependencies=[Depends(require_module_for_method("cms")), Depends(no_store)]
)


# ---------------------------------------------------------------------------
# Public CMS Builder Endpoints
# ---------------------------------------------------------------------------


@public_router.get("/home/layout", response_model=HomeLayoutPublicResponse)
async def read_public_home_layout(db: DbSession) -> HomeLayoutPublicResponse:
    """Published homepage section ordering, visibility, custom blocks, and styling."""
    return await cms_builder_service.get_home_layout_public(db)


@public_router.get("/pages/{slug}", response_model=CustomPagePublic)
async def read_public_custom_page(slug: str, db: DbSession) -> CustomPagePublic:
    """Published custom CMS page by slug (returns 404 if draft or missing)."""
    return await cms_builder_service.get_custom_page_public(db, slug)


# ---------------------------------------------------------------------------
# Admin Homepage Layout & Section Builder
# ---------------------------------------------------------------------------


@admin_router.get("/home/layout", response_model=HomeLayoutAdminResponse)
async def read_admin_home_layout(db: DbSession) -> HomeLayoutAdminResponse:
    return await cms_builder_service.get_home_layout_admin(db)


@admin_router.put("/home/layout/draft", response_model=HomeLayoutAdminResponse)
async def save_admin_home_layout_draft(
    db: DbSession, actor: CurrentUser, payload: HomeLayoutWrite
) -> HomeLayoutAdminResponse:
    return await cms_builder_service.save_home_layout_draft(db, payload, actor_id=actor.id)


@admin_router.post("/home/layout/publish", response_model=HomeLayoutAdminResponse)
async def publish_admin_home_layout(
    db: DbSession,
    actor: CurrentUser,
    payload: HomeLayoutWrite | None = None,
) -> HomeLayoutAdminResponse:
    return await cms_builder_service.publish_home_layout(db, payload, actor_id=actor.id)


@admin_router.get("/home/layout/revisions", response_model=list[CmsRevisionSummary])
async def list_admin_home_layout_revisions(db: DbSession) -> list[CmsRevisionSummary]:
    return await cms_builder_service.list_revisions(db, cms_builder_service.TARGET_HOME_LAYOUT)


@admin_router.post(
    "/home/layout/revisions/{revision_id}/restore", response_model=HomeLayoutAdminResponse
)
async def restore_admin_home_layout_revision(
    revision_id: UUID,
    db: DbSession,
    actor: CurrentUser,
) -> HomeLayoutAdminResponse:
    return await cms_builder_service.restore_home_layout_revision(
        db, revision_id, actor_id=actor.id
    )


# ---------------------------------------------------------------------------
# Admin Dynamic Custom CMS Pages
# ---------------------------------------------------------------------------


@admin_router.get("/pages", response_model=list[CustomPageSummary])
async def list_admin_custom_pages(db: DbSession) -> list[CustomPageSummary]:
    return await cms_builder_service.list_custom_pages(db)


@admin_router.post(
    "/pages", response_model=CustomPageDetail, status_code=status.HTTP_201_CREATED
)
async def create_admin_custom_page(
    db: DbSession, actor: CurrentUser, payload: CustomPageCreate
) -> CustomPageDetail:
    return await cms_builder_service.create_custom_page(db, payload, actor_id=actor.id)


@admin_router.get("/pages/{page_id}", response_model=CustomPageDetail)
async def read_admin_custom_page(page_id: UUID, db: DbSession) -> CustomPageDetail:
    return await cms_builder_service.get_custom_page_admin(db, page_id)


@admin_router.put("/pages/{page_id}/draft", response_model=CustomPageDetail)
async def save_admin_custom_page_draft(
    page_id: UUID,
    db: DbSession,
    actor: CurrentUser,
    payload: CustomPageWrite,
) -> CustomPageDetail:
    return await cms_builder_service.save_custom_page_draft(
        db, page_id, payload, actor_id=actor.id
    )


@admin_router.post("/pages/{page_id}/publish", response_model=CustomPageDetail)
async def publish_admin_custom_page(
    page_id: UUID,
    db: DbSession,
    actor: CurrentUser,
    payload: CustomPageWrite | None = None,
) -> CustomPageDetail:
    return await cms_builder_service.publish_custom_page(
        db, page_id, payload, actor_id=actor.id
    )


@admin_router.post("/pages/{page_id}/unpublish", response_model=CustomPageDetail)
async def unpublish_admin_custom_page(
    page_id: UUID,
    db: DbSession,
    actor: CurrentUser,
) -> CustomPageDetail:
    return await cms_builder_service.unpublish_custom_page(db, page_id, actor_id=actor.id)


@admin_router.post(
    "/pages/{page_id}/revisions/{revision_id}/restore", response_model=CustomPageDetail
)
async def restore_admin_custom_page_revision(
    page_id: UUID,
    revision_id: UUID,
    db: DbSession,
    actor: CurrentUser,
    body: PublishNoteRequest | None = None,
) -> CustomPageDetail:
    del body
    return await cms_builder_service.restore_custom_page_revision(
        db, page_id, revision_id, actor_id=actor.id
    )


@admin_router.delete("/pages/{page_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_admin_custom_page(page_id: UUID, db: DbSession) -> Response:
    await cms_builder_service.delete_custom_page(db, page_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
