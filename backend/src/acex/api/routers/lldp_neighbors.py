from acex.api import auth as _auth
from acex.constants import BASE_URL
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("oper.read"))
_WRITE = Depends(_auth.require_permission("oper.report"))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/operations")
    tags = ["Operations"]

    lm = automation_engine.lldp_neighbor_manager

    router.add_api_route("/lldp_neighbors", lm.upload_neighbors, methods=["POST"], tags=tags, dependencies=[_WRITE])
    router.add_api_route(
        "/lldp_neighbors/by-site/{site}", lm.get_neighbors_by_site, methods=["GET"], tags=tags, dependencies=[_READ]
    )
    router.add_api_route(
        "/lldp_neighbors/{node_instance_id}", lm.get_neighbors, methods=["GET"], tags=tags, dependencies=[_READ]
    )
    router.add_api_route(
        "/lldp_neighbors/{node_instance_id}/reverse",
        lm.get_reverse_neighbors,
        methods=["GET"],
        tags=tags,
        dependencies=[_READ],
    )

    return router
