import inspect

from acex.api import auth as _auth
from acex.constants import BASE_URL
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("nodes.read"))
_WRITE = Depends(_auth.require_permission("nodes.write"))


def get_response_model(func):
    sig = inspect.signature(func)
    return_annotation = sig.return_annotation
    if return_annotation is inspect.Signature.empty:
        return None
    return return_annotation


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/inventory")
    tags = ["Inventory"]

    plug = automation_engine.inventory.logical_nodes
    # The values the list filters on; before the CRUD routes, or `/{id}` takes it for an id.
    router.add_api_route(
        "/logical_nodes/filter_options",
        plug.filter_options,
        methods=["GET"],
        response_model=get_response_model(plug.filter_options),
        tags=tags,
        dependencies=[_READ],
    )

    for cap in plug.capabilities:
        func = getattr(plug, cap)
        path = plug.path(cap)
        method = plug.http_verb(cap)
        response_model = get_response_model(func)

        router.add_api_route(
            f"/logical_nodes{path}",
            func,
            methods=[method],
            response_model=response_model,
            tags=tags,
            dependencies=[_READ if method == "GET" else _WRITE],
        )

    router.add_api_route(
        "/logical_nodes/{id}/configuration",
        plug.get_configuration,
        methods=["GET"],
        response_model=get_response_model(plug.get_configuration),
        tags=tags,
        dependencies=[_READ],
    )

    return router
