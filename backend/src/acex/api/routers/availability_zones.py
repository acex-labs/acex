from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.models.availability_zone import AvailabilityZoneResponse
from acex_devkit.models.pagination import PaginatedResponse
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("sites.read"))
_WRITE = Depends(_auth.require_permission("sites.write"))


def create_router(automation_engine):
    zones = automation_engine.inventory.availability_zones
    router = APIRouter(prefix=f"{BASE_URL}/inventory/availability_zones")
    tags = ["Inventory"]

    router.add_api_route(
        "", zones.create, methods=["POST"], response_model=AvailabilityZoneResponse, tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "",
        zones.query,
        methods=["GET"],
        response_model=PaginatedResponse[AvailabilityZoneResponse],
        tags=tags,
        dependencies=[_READ],
    )
    router.add_api_route(
        "/{id}", zones.get, methods=["GET"], response_model=AvailabilityZoneResponse, tags=tags, dependencies=[_READ]
    )
    router.add_api_route(
        "/{id}",
        zones.update,
        methods=["PATCH"],
        response_model=AvailabilityZoneResponse,
        tags=tags,
        dependencies=[_WRITE],
    )
    router.add_api_route("/{id}", zones.delete, methods=["DELETE"], tags=tags, dependencies=[_WRITE])
    return router
