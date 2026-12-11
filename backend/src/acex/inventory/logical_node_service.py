import inspect
from typing import Annotated

from acex.inventory.uniqueness import LOGICAL_NODE_HOSTNAME, as_id, require_text, unique
from acex.models import LogicalNode
from acex.models.authorship import dump_with_audit
from acex.models.node import Node
from acex.placements import NOWHERE, Placement, Placements
from acex.search.match import as_list, distinct_values, exact_any, quick_match
from acex.utils.identity import key_of
from acex_devkit.models.logical_node import (
    LogicalNodeConfigResponse,
    LogicalNodeListResponse,
    LogicalNodeResponse,
    LogicalNodeRowResponse,
)
from acex_devkit.models.pagination import PaginatedResponse
from fastapi import HTTPException, Query
from pydantic import BaseModel
from sqlmodel import select


class LogicalNodeFilterOptions(BaseModel):
    """The values the logical node list can be filtered on that are not a fixed set: the ones logical nodes have."""

    role: list[str]


class LogicalNodeService:
    """Service layer för LogicalNode business logic inklusive kompilering."""

    def __init__(self, adapter, config_compiler, integrations, db_manager=None, telemetry_agent_manager=None):
        self.adapter = adapter
        self.config_compiler = config_compiler
        self.integrations = integrations
        self.db_manager = db_manager
        self.telemetry_agent_manager = telemetry_agent_manager
        # Without a database there is no placement, and a region filter says nothing, as it never did.
        self.placements = Placements(db_manager) if db_manager else None

    async def _call_method(self, method, *args, **kwargs):
        """Helper för att hantera både sync och async metoder."""
        if inspect.iscoroutinefunction(method):
            return await method(*args, **kwargs)
        else:
            return method(*args, **kwargs)

    async def _apply_compilation(self, logical_node, resolve: bool = False):
        """Helper för att applicera kompilering sync eller async."""
        if self.config_compiler and logical_node:
            if inspect.iscoroutinefunction(self.config_compiler.compile):
                return await self.config_compiler.compile(logical_node, self.integrations, resolve)
            else:
                return self.config_compiler.compile(logical_node, self.integrations, resolve)
        return logical_node

    async def create(self, logical_node: LogicalNode) -> LogicalNodeRowResponse:
        """Add a logical node; 409 if its hostname is taken."""
        logical_node.hostname = require_text(logical_node.hostname, "hostname")
        async with unique(self.adapter, LOGICAL_NODE_HOSTNAME, logical_node.hostname):
            result = await self._call_method(self.adapter.create, logical_node)
        return result

    def _placement(self, site: str | None) -> Placement:
        return self.placements.of_site(site) if self.placements else NOWHERE

    async def _existing(self, id: str):
        """The logical node, or 404."""
        ln = await self._call_method(self.adapter.get, id)
        if ln is None:
            raise HTTPException(status_code=404, detail="Logical node not found")
        return ln

    async def get(self, id: str) -> LogicalNodeResponse:
        ln = await self._existing(id)
        placement = self._placement(ln.site)
        return LogicalNodeResponse(
            **dump_with_audit(ln), region=placement.region, availability_zone=placement.availability_zone
        )

    async def compile(self, id: str, resolve: bool = False):
        """The logical node compiled: its composed configuration and the components behind it."""
        ln = await self._existing(id)
        return await self._apply_compilation(ln, resolve=resolve)

    async def get_configuration(self, id: str, resolve: bool = False) -> LogicalNodeConfigResponse:
        compiled = await self.compile(id, resolve=resolve)
        placement = self._placement(compiled.logical_node.site if compiled.logical_node else None)
        return compiled.config_response.model_copy(
            update={"region": placement.region, "availability_zone": placement.availability_zone}
        )

    async def query(
        self,
        role: Annotated[list[str] | None, Query()] = None,
        site: Annotated[list[str] | None, Query()] = None,
        region: Annotated[list[str] | None, Query()] = None,
        availability_zone: Annotated[list[str] | None, Query()] = None,
        sequence: int = None,
        hostname: str = None,
        assigned: bool | None = None,
        limit: int = 100,
        offset: int = 0,
        q: str | None = None,  # text found in the hostname, site or role, or the number that is the id
    ) -> PaginatedResponse[LogicalNodeListResponse]:
        """The logical nodes, filtered and searched, a page of them.

        `role`, `site`, `region` and `availability_zone` may each be given more than once: a logical node matches a
        filter when it has any of its values. `role` and `site` match a whole value, ignoring case (`hq` is not also
        `hq-2`). A `region` is every site in it, directly or through its availability zones, and an
        `availability_zone` every site in that zone; with `site` too a logical node has to be at one of those sites.
        `hostname` is matched as a part of the name. Every filter narrows the result together with the others, and
        with `q`.
        """

        query_filters = {
            k: v
            for k, v in {
                "sequence": sequence,
                "hostname": hostname,
            }.items()
            if v is not None
        }

        extra_filters = []
        if self.placements:
            site_names = self.placements.allowed(as_list(region), as_list(site), as_list(availability_zone))
        else:
            site_names = as_list(site) or None
        if site_names is not None and not site_names:
            return PaginatedResponse(items=[], total=0, limit=limit, offset=offset)
        if site_names:
            extra_filters.append(exact_any(LogicalNode.site, site_names))
        roles = as_list(role)
        if roles:
            extra_filters.append(exact_any(LogicalNode.role, roles))
        if assigned is not None:
            assigned_ids = select(Node.logical_node_id)
            if assigned:
                extra_filters.append(LogicalNode.id.in_(assigned_ids))
            else:
                extra_filters.append(~LogicalNode.id.in_(assigned_ids))
        text = (q or "").strip()
        if text:
            extra_filters.append(
                quick_match(text, (LogicalNode.hostname, LogicalNode.site, LogicalNode.role), id_column=LogicalNode.id)
            )

        result = await self._call_method(
            self.adapter.query, filters=query_filters, extra_filters=extra_filters or None, limit=limit, offset=offset
        )

        items_raw = result["items"]
        placements = self.placements.of(ln.site for ln in items_raw if ln.site) if self.placements else {}
        items = []
        for ln in items_raw:
            placement = placements.get(ln.site, NOWHERE)
            items.append(
                LogicalNodeListResponse(
                    **dump_with_audit(ln), region=placement.region, availability_zone=placement.availability_zone
                )
            )

        return PaginatedResponse(items=items, total=result["total"], limit=limit, offset=offset)

    async def filter_options(self) -> LogicalNodeFilterOptions:
        """The roles that logical nodes have, for the list's filters to offer.

        Roles are free text, which is why the logical nodes are asked; the sets of sites and regions come from their
        own lists.
        """
        return LogicalNodeFilterOptions(**distinct_values(self.adapter, {"role": LogicalNode.role}))

    def _node_ids(self, logical_node_id: str) -> list[int]:
        # External plugins may use non-integer IDs; those never link to Node rows.
        if not self.db_manager or not str(logical_node_id).isdigit():
            return []
        session = next(self.db_manager.get_session())
        try:
            return list(session.scalars(select(Node.id).where(Node.logical_node_id == int(logical_node_id))).all())
        finally:
            session.close()

    async def update(self, id: str, logical_node: LogicalNode) -> LogicalNodeRowResponse:
        # A changed hostname must be free. One left as it is is not checked (the frontend sends every field).
        hostname = None
        hostname_changed = False
        if "hostname" in logical_node.model_fields_set:
            current = await self._call_method(self.adapter.get, id)
            if current is None:
                raise HTTPException(status_code=404, detail="Logical node not found")
            hostname = require_text(logical_node.hostname, "hostname")
            hostname_changed = key_of(hostname) != key_of(current.hostname)
            logical_node.hostname = hostname

        async with unique(
            self.adapter, LOGICAL_NODE_HOSTNAME, hostname, exclude_id=as_id(id), skip=not hostname_changed
        ):
            # site/role are telemetry rule fields — agents covering this logical
            # node's instances before or after the change get a new revision.
            if self.telemetry_agent_manager is None:
                return await self._call_method(self.adapter.update, id, logical_node)
            with self.telemetry_agent_manager.bumping_revisions_for_nodes(self._node_ids(id)):
                return await self._call_method(self.adapter.update, id, logical_node)

    async def delete(self, id: str):
        result = await self._call_method(self.adapter.delete, id)
        return result

    @property
    def capabilities(self):
        return self.adapter.capabilities

    def path(self, capability):
        return self.adapter.path(capability)

    def http_verb(self, capability):
        return self.adapter.http_verb(capability)
