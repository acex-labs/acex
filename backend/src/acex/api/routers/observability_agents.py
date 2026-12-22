from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.models.agent_manifest import AckResult, AgentNodeSetResult
from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

_READ = Depends(_auth.require_permission("observability.read"))
_WRITE = Depends(_auth.require_permission("observability.write"))
_REPORT = Depends(_auth.require_permission("observability.report"))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/observability")
    tags = ["Observability"]

    tam = automation_engine.inventory.telemetry_agent_manager

    router.add_api_route("/agents", tam.create, methods=["POST"], tags=tags, dependencies=[_WRITE])
    router.add_api_route("/agents", tam.query, methods=["GET"], tags=tags, dependencies=[_READ])
    router.add_api_route("/agents/{id}", tam.get, methods=["GET"], tags=tags, dependencies=[_READ])
    router.add_api_route("/agents/{id}", tam.update, methods=["PATCH"], tags=tags, dependencies=[_WRITE])
    router.add_api_route("/agents/{id}", tam.delete, methods=["DELETE"], tags=tags, dependencies=[_WRITE])
    router.add_api_route(
        "/agents/{id}/nodes",
        tam.set_nodes,
        methods=["PUT"],
        response_model=AgentNodeSetResult,
        tags=tags,
        dependencies=[_WRITE],
    )
    router.add_api_route(
        "/agents/{id}/nodes/{node_id}", tam.add_node, methods=["POST"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/agents/{id}/nodes/{node_id}", tam.remove_node, methods=["DELETE"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route("/agents/{id}/rules", tam.add_rule, methods=["POST"], tags=tags, dependencies=[_WRITE])
    router.add_api_route(
        "/agents/{id}/rules/{rule_id}", tam.remove_rule, methods=["DELETE"], tags=tags, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/agents/{id}/config",
        tam.get_config,
        methods=["GET"],
        response_class=PlainTextResponse,
        tags=tags,
        # Anyone may read the config with its secrets masked; asking for them in the clear needs the permission.
        dependencies=[_READ, Depends(_auth.require_permission_to_reveal("observability.secrets.reveal"))],
    )
    router.add_api_route(
        "/agents/{id}/ack", tam.ack, methods=["POST"], response_model=AckResult, tags=tags, dependencies=[_REPORT]
    )

    return router
