"""Operational state: what drivers last read from each node, one snapshot per node and kind."""

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.oper.state import OperState
from acex_devkit.models.oper import OperKind, OperKindInfo, OperSnapshot, OperUpload, OperUploadResult
from fastapi import APIRouter, Depends, Query

_READ = Depends(_auth.require_permission("oper.read"))
_WRITE = Depends(_auth.require_permission("oper.write"))


class OperRoutes:
    def __init__(self, state: OperState):
        self.state = state

    def kinds(self) -> list[OperKindInfo]:
        """The kinds of operational state there are."""
        return self.state.kinds()

    async def list_snapshots(
        self,
        kind: OperKind,
        node_id: list[int] = Query(default=[]),  # noqa: B008
        site: str | None = None,
        region: str | None = None,
        availability_zone: str | None = None,
    ) -> list[OperSnapshot]:
        """The latest snapshot of a kind of each node that has one, narrowed by node and place (exact names)."""
        return await self.state.list(kind, node_id or None, site, region, availability_zone)

    async def get(self, kind: OperKind, node_id: int) -> OperSnapshot:
        """A node's latest snapshot of a kind; 404 when it has none."""
        return await self.state.get(kind, node_id)

    def upload(self, upload: OperUpload) -> OperUploadResult:
        """A collector's snapshot of a node, which replaces the one before it."""
        return self.state.upload(upload)


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/oper", tags=["Operational state"])
    routes = OperRoutes(automation_engine.oper)
    router.add_api_route("", routes.kinds, methods=["GET"], dependencies=[_READ], summary="List the kinds")
    router.add_api_route(
        "/snapshots", routes.upload, methods=["POST"], dependencies=[_WRITE], summary="Send a node's snapshot"
    )
    router.add_api_route(
        "/{kind}", routes.list_snapshots, methods=["GET"], dependencies=[_READ], summary="List snapshots"
    )
    router.add_api_route(
        "/{kind}/{node_id}", routes.get, methods=["GET"], dependencies=[_READ], summary="Get a node's snapshot"
    )
    return router
