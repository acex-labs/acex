from acex.constants import BASE_URL
from acex_devkit.models.availability_zone import AvailabilityZoneResponse
from acex_devkit.models.pagination import PaginatedResponse
from fastapi import APIRouter


def create_router(automation_engine):
    zones = automation_engine.inventory.availability_zones
    router = APIRouter(prefix=f"{BASE_URL}/inventory/availability_zones")
    tags = ["Inventory"]

    router.add_api_route("", zones.create, methods=["POST"], response_model=AvailabilityZoneResponse, tags=tags)
    router.add_api_route(
        "", zones.query, methods=["GET"], response_model=PaginatedResponse[AvailabilityZoneResponse], tags=tags
    )
    router.add_api_route("/{id}", zones.get, methods=["GET"], response_model=AvailabilityZoneResponse, tags=tags)
    router.add_api_route("/{id}", zones.update, methods=["PATCH"], response_model=AvailabilityZoneResponse, tags=tags)
    router.add_api_route("/{id}", zones.delete, methods=["DELETE"], tags=tags)
    return router
