from acex.api import auth as _auth
from acex.constants import BASE_URL
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("nodes.read"))
_WRITE = Depends(_auth.require_permission("nodes.write"))


def get_stuff():
    return "hej"


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/inventory")
    tags = ["Inventory"]

    manager = automation_engine.mgmt_con_manager

    router.add_api_route(
        "/management_connections", manager.create_connection, methods=["POST"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/management_connections", manager.list_connections, methods=["GET"], tags=tags, dependencies=[_READ]
    )
    router.add_api_route(
        "/management_connections/{id}", manager.get_connection, methods=["GET"], tags=tags, dependencies=[_READ]
    )
    router.add_api_route(
        "/management_connections/{id}", manager.update_connection, methods=["PATCH"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/management_connections/{id}", manager.delete_connection, methods=["DELETE"], tags=tags, dependencies=[_WRITE]
    )
    return router
