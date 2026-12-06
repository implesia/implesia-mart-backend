"""Dropshipper Marketing Kit per Product endpoints (/api/v1/dropshipper/marketing-kit/*)."""

import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse

from app.api.deps import DbSession, RequireApprovedDropshipper, no_store
from app.rate_limit import limiter
from app.services import dropship_marketing_kit_service as svc
from app.services.dropship_marketing_kit_service import (
    MarketingFooterUpdateRequest,
    MarketingKitDetailRead,
    MarketingShareRequest,
    PartnerMarketingStatsRead,
)

router = APIRouter(dependencies=[Depends(no_store)])


@router.get("/marketing-kit/products/{product_id}", response_model=MarketingKitDetailRead)
async def get_product_marketing_kit(
    product_id: uuid.UUID,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> MarketingKitDetailRead:
    return await svc.get_marketing_kit_detail(db, user, product_id)


@router.get("/marketing-kit/products/{product_id}/download.zip")
@limiter.limit("12/minute")
async def download_product_marketing_kit_zip(
    product_id: uuid.UUID,
    request: Request,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> StreamingResponse:
    del request
    filename, stream = await svc.build_marketing_kit_zip_stream(
        db,
        user,
        product_id,
    )
    return StreamingResponse(
        stream,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post(
    "/marketing-kit/products/{product_id}/share",
    response_model=svc.MarketingProductStats,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("60/minute")
async def record_marketing_kit_share(
    product_id: uuid.UUID,
    request: Request,
    payload: MarketingShareRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> svc.MarketingProductStats:
    del request
    return await svc.record_share_event(db, user, product_id, payload.channel)


@router.patch("/marketing-kit/footer")
async def update_marketing_kit_footer(
    payload: MarketingFooterUpdateRequest,
    db: DbSession,
    user: RequireApprovedDropshipper,
) -> dict[str, str]:
    saved = await svc.update_marketing_footer(db, user, payload.marketing_footer)
    return {"marketing_footer": saved}


@router.get("/marketing-kit/stats", response_model=PartnerMarketingStatsRead)
async def get_marketing_kit_stats(
    db: DbSession,
    user: RequireApprovedDropshipper,
    limit: int = Query(default=5, ge=1, le=20),
) -> PartnerMarketingStatsRead:
    return await svc.get_partner_marketing_stats(db, user, limit=limit)
