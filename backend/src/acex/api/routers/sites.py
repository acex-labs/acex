import inspect

from acex.api import auth as _auth
from acex.constants import BASE_URL
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("sites.read"))
_WRITE = Depends(_auth.require_permission("sites.write"))


def get_response_model(func):
    sig = inspect.signature(func)
    return_annotation = sig.return_annotation
    if return_annotation is inspect.Signature.empty:
        return None
    return return_annotation


def create_router(automation_engine):

    if not hasattr(automation_engine.inventory, "sites"):
        return None

    router = APIRouter(prefix=f"{BASE_URL}/inventory")
    tags = ["Inventory"]

    plug = automation_engine.inventory.sites
    # The values the list filters on; before the CRUD routes, or `/{id}` takes it for an id.
    router.add_api_route(
        "/sites/filter_options",
        plug.filter_options,
        methods=["GET"],
        response_model=get_response_model(plug.filter_options),
        tags=tags,
        dependencies=[_READ],
    )

    for cap in plug.capabilities:
        func = getattr(plug, cap)

        response_model = get_response_model(func)
        path = plug.path(cap)
        method = plug.http_verb(cap)
        router.add_api_route(
            f"/sites{path}",
            func,
            methods=[method],
            response_model=response_model,
            tags=tags,
            dependencies=[_READ if method == "GET" else _WRITE],
        )
    return router
