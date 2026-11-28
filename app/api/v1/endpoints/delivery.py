from fastapi import APIRouter, Response

from app.api.deps import DbSession
from app.schemas.courier import DeliveryLocationsResponse
from app.schemas.delivery import DeliveryRatesRead
from app.services import delivery_service, public_cache
from app.services.courier import steadfast_service

router = APIRouter()


@router.get("", response_model=DeliveryRatesRead)
async def read_delivery_rates(db: DbSession) -> Response:
    return await public_cache.cached_json_response(
        public_cache.DELIVERY_RATES_KEY,
        lambda: delivery_service.get_rates(db),
    )


@router.get("/locations", response_model=DeliveryLocationsResponse)
async def read_delivery_locations(
    response: Response, db: DbSession
) -> DeliveryLocationsResponse:
    response.headers["Cache-Control"] = "public, max-age=300"
    return await steadfast_service.get_public_delivery_locations(db)
