"""Operational state: what the drivers last read from each node, one snapshot per node and kind.

Each kind keeps its snapshots where it suits it: most in the one table of snapshots, LLDP neighbours in the table the
topology reads. A kind's snapshot uses the identities metrics use, so that a port is the same port in both.
"""

import hashlib
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable
from datetime import UTC, datetime

from acex.interface_naming import NodeInterfaceNaming
from acex.lldp.lldp_neighbor_manager import LldpNeighborManager
from acex.models.lldp_neighbor import LldpNeighbor
from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex.models.oper_snapshot import OperSnapshotRow
from acex.oper.asset_version import AssetVersionFromFacts
from acex.placements import Placements
from acex_devkit.models.lldp_neighbor import LldpNeighborUpload
from acex_devkit.models.oper import (
    FactsSnapshot,
    LldpNeighborsSnapshot,
    OperKind,
    OperKindInfo,
    OperLldpNeighbor,
    OperSnapshotBase,
    OperUploadResult,
)
from fastapi import HTTPException
from pydantic import BaseModel
from sqlmodel import select

log = logging.getLogger(__name__)


class OperKindStore(ABC):
    """Where the snapshots of one kind are kept, and how they are read and replaced."""

    kind: OperKind
    description: str

    def __init__(self, db_manager):
        self.db = db_manager

    @abstractmethod
    async def read(self, node_ids: list[int], hostnames: dict[int, str], naming: NodeInterfaceNaming) -> list:
        """The snapshots of these nodes that there are."""

    @abstractmethod
    def write(self, node_id: int, data) -> OperUploadResult:
        """Replaces the node's snapshot with this one."""


class SnapshotTable(OperKindStore):
    """A kind kept in the table of snapshots, as the JSON of its model."""

    snapshot: type[OperSnapshotBase]

    async def read(self, node_ids: list[int], hostnames: dict[int, str], naming: NodeInterfaceNaming) -> list:
        session = next(self.db.get_session())
        try:
            rows = session.exec(
                select(OperSnapshotRow)
                .where(OperSnapshotRow.kind == self.kind.value, OperSnapshotRow.node_id.in_(node_ids))
                .order_by(OperSnapshotRow.node_id)
            ).all()
        finally:
            session.close()
        return [
            self.snapshot(node_id=r.node_id, node=hostnames.get(r.node_id), collected_at=r.collected_at, data=r.data)
            for r in rows
        ]

    def write(self, node_id: int, data: BaseModel) -> OperUploadResult:
        content = data.model_dump(mode="json")
        digest = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        now = datetime.now(UTC)
        session = next(self.db.get_session())
        try:
            row = session.exec(
                select(OperSnapshotRow).where(OperSnapshotRow.node_id == node_id, OperSnapshotRow.kind == self.kind)
            ).first()
            changed = row is None or row.hash != digest
            if row is None:
                row = OperSnapshotRow(node_id=node_id, kind=self.kind.value, hash=digest, data=content)
            elif changed:
                row.hash, row.data, row.changed_at = digest, content, now
            row.collected_at = now
            session.add(row)
            session.commit()
        finally:
            session.close()
        return OperUploadResult(node_id=node_id, kind=self.kind, changed=changed, collected_at=now)


class FactsStore(SnapshotTable):
    kind = OperKind.facts
    description = "What the device says it is: vendor, OS and its version, hardware model and serial number."
    snapshot = FactsSnapshot


class LldpNeighborsStore(OperKindStore):
    """LLDP and CDP neighbours, kept where the topology reads them; each local port also by its identity."""

    kind = OperKind.lldp_neighbors
    description = "The neighbours the device sees over LLDP or CDP, each local interface by name and identity."

    def __init__(self, db_manager, manager: LldpNeighborManager):
        super().__init__(db_manager)
        self.manager = manager

    async def read(self, node_ids: list[int], hostnames: dict[int, str], naming: NodeInterfaceNaming) -> list:
        session = next(self.db.get_session())
        try:
            rows = session.exec(
                select(LldpNeighbor)
                .where(LldpNeighbor.node_instance_id.in_(node_ids))
                .order_by(LldpNeighbor.node_instance_id, LldpNeighbor.local_interface)
            ).all()
        finally:
            session.close()
        by_node: dict[int, list[LldpNeighbor]] = {}
        for row in rows:
            by_node.setdefault(row.node_instance_id, []).append(row)
        snapshots = []
        for node_id, neighbours in by_node.items():
            data = [
                OperLldpNeighbor(
                    local_interface=n.local_interface,
                    local_interface_identity=await naming.identity(node_id, n.local_interface),
                    remote_device=n.remote_device,
                    remote_interface=n.remote_interface,
                    remote_node_id=n.remote_node_id,
                    discovery_protocol=n.discovery_protocol,
                )
                for n in neighbours
            ]
            collected_at = max(n.collected_at for n in neighbours)
            snapshots.append(
                LldpNeighborsSnapshot(
                    node_id=node_id, node=hostnames.get(node_id), collected_at=collected_at, data=data
                )
            )
        return snapshots

    def write(self, node_id: int, data: list) -> OperUploadResult:
        try:
            self.manager.upload_neighbors(LldpNeighborUpload(node_instance_id=node_id, neighbors=data))
            changed = True
        except HTTPException as e:
            if e.status_code != 409:
                raise
            changed = False  # the same neighbours as before
        return OperUploadResult(node_id=node_id, kind=self.kind, changed=changed, collected_at=datetime.now(UTC))


class OperState:
    """The operational state of the nodes, per kind: listed by node and place, and replaced by collectors."""

    def __init__(self, db_manager, node_instances, lldp_neighbors: LldpNeighborManager):
        self.db = db_manager
        self.node_instances = node_instances
        self.asset_versions = AssetVersionFromFacts(db_manager)
        self.stores: dict[OperKind, OperKindStore] = {
            store.kind: store for store in (FactsStore(db_manager), LldpNeighborsStore(db_manager, lldp_neighbors))
        }

    def kinds(self) -> list[OperKindInfo]:
        return [OperKindInfo(kind=store.kind, description=store.description) for store in self.stores.values()]

    async def list(
        self,
        kind: OperKind,
        node_ids: Iterable[int] | None = None,
        site: str | None = None,
        region: str | None = None,
        availability_zone: str | None = None,
        scope: set[int] | None = None,
    ) -> list:
        """The snapshots of a kind, of the nodes that pass every filter given and are in the caller's scope."""
        hostnames = self.nodes(node_ids, site, region, availability_zone, scope)
        if not hostnames:
            return []
        naming = NodeInterfaceNaming(self.node_instances)
        return await self.stores[kind].read(sorted(hostnames), hostnames, naming)

    async def get(self, kind: OperKind, node_id: int, scope: set[int] | None = None):
        found = await self.list(kind, node_ids=[node_id], scope=scope)
        if not found:
            raise HTTPException(status_code=404, detail=f"Node {node_id} has no {kind.value} yet")
        return found[0]

    def upload(self, upload) -> OperUploadResult:
        if not self.nodes([upload.node_id]):
            raise HTTPException(status_code=404, detail=f"Node instance {upload.node_id} not found")
        result = self.stores[upload.kind].write(upload.node_id, upload.data)
        if upload.kind is OperKind.facts:
            # Every upload, changed or not (the asset may have been edited since); a failure must not fail the upload.
            try:
                self.asset_versions.apply(upload.node_id, upload.data)
            except Exception:
                log.exception("Could not keep the asset of node %s at the version it reports", upload.node_id)
        return result

    def nodes(
        self,
        node_ids: Iterable[int] | None = None,
        site: str | None = None,
        region: str | None = None,
        availability_zone: str | None = None,
        scope: set[int] | None = None,
    ) -> dict[int, str]:
        """The hostname of each node that passes the filters. Places are matched by their exact names."""
        statement = select(Node.id, LogicalNode.hostname).join(LogicalNode, Node.logical_node_id == LogicalNode.id)
        if node_ids is not None:
            statement = statement.where(Node.id.in_(list(node_ids)))
        if scope is not None:
            statement = statement.where(Node.id.in_(list(scope)))
        if site:
            statement = statement.where(LogicalNode.site == site)
        if region:
            statement = statement.where(LogicalNode.site.in_(Placements.sites_in_regions([region])))
        if availability_zone:
            statement = statement.where(LogicalNode.site.in_(Placements.sites_in_zones([availability_zone])))
        session = next(self.db.get_session())
        try:
            return dict(session.exec(statement).all())
        finally:
            session.close()
