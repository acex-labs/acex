from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.models.agent_manifest import AckResult, AgentNodeSetResult
from acex_devkit.models.collection_state import AgentCollectionSummary, CollectionResultsAccepted
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("collection.read"))
_WRITE = Depends(_auth.require_permission("collection.write"))
_REPORT = Depends(_auth.require_permission("collection.report"))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/inventory")
    tags = ["Inventory"]

    cam = automation_engine.inventory.collection_agent_manager

    router.add_api_route("/collection_agents", cam.create, methods=["POST"], tags=tags, dependencies=[_WRITE])
    router.add_api_route("/collection_agents", cam.query, methods=["GET"], tags=tags, dependencies=[_READ])
    router.add_api_route("/collection_agents/{id}", cam.get, methods=["GET"], tags=tags, dependencies=[_READ])
    router.add_api_route("/collection_agents/{id}", cam.update, methods=["PATCH"], tags=tags, dependencies=[_WRITE])
    router.add_api_route("/collection_agents/{id}", cam.delete, methods=["DELETE"], tags=tags, dependencies=[_WRITE])

    router.add_api_route(
        "/collection_agents/{id}/nodes",
        cam.set_nodes,
        methods=["PUT"],
        response_model=AgentNodeSetResult,
        tags=tags,
        dependencies=[_WRITE],
    )
    router.add_api_route(
        "/collection_agents/{id}/nodes/{node_id}", cam.add_node, methods=["POST"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/collection_agents/{id}/nodes/{node_id}", cam.remove_node, methods=["DELETE"], tags=tags, dependencies=[_WRITE]
    )

    router.add_api_route(
        "/collection_agents/{id}/rules", cam.add_rule, methods=["POST"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/collection_agents/{id}/rules/{rule_id}", cam.remove_rule, methods=["DELETE"], tags=tags, dependencies=[_WRITE]
    )

    router.add_api_route(
        "/collection_agents/{id}/ack",
        cam.ack_manifest,
        methods=["POST"],
        response_model=AckResult,
        tags=tags,
        dependencies=[_REPORT],
    )
    router.add_api_route(
        "/collection_agents/{id}/manifest", cam.get_manifest, methods=["GET"], tags=tags, dependencies=[_READ]
    )
    router.add_api_route(
        "/collection_agents/{id}/collection",
        cam.collection_summary,
        methods=["GET"],
        response_model=AgentCollectionSummary,
        tags=tags,
        dependencies=[_READ],
    )
    router.add_api_route(
        "/collection_agents/{id}/results",
        cam.report_results,
        methods=["POST"],
        response_model=CollectionResultsAccepted,
        tags=tags,
        dependencies=[_REPORT],
    )

    return router
