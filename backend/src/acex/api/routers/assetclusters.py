from acex.api import auth as _auth
from acex.constants import BASE_URL
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("nodes.read"))
_WRITE = Depends(_auth.require_permission("nodes.write"))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/inventory")
    tags = ["Inventory"]

    acm = automation_engine.inventory.asset_cluster_manager

    router.add_api_route("/asset_clusters", acm.create_cluster, methods=["POST"], tags=tags, dependencies=[_WRITE])
    router.add_api_route("/asset_clusters", acm.list_clusters, methods=["GET"], tags=tags, dependencies=[_READ])
    router.add_api_route("/asset_clusters/{id}", acm.get_cluster, methods=["GET"], tags=tags, dependencies=[_READ])
    router.add_api_route(
        "/asset_clusters/{id}", acm.update_cluster, methods=["PATCH"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/asset_clusters/{id}", acm.delete_cluster, methods=["DELETE"], tags=tags, dependencies=[_WRITE]
    )
    return router
