"""Operational state: what the drivers last read from a node, one snapshot per node and kind.

Kept apart from metrics, which are time series of telemetry: a snapshot is the latest of its kind, replaced when the
node is read again. It uses the identities metrics use, `node_id` and an interface by name and by identity, so that
a port is the same port in both.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from acex_devkit.drivers.naming import InterfaceIdentity
from acex_devkit.models.lldp_neighbor import LldpNeighborEntry
from acex_devkit.models.state import DeviceFacts


class OperKind(StrEnum):
    #: What the device says it is: vendor, OS and version, model, serial number.
    facts = "facts"
    #: The neighbours the device sees over LLDP or CDP.
    lldp_neighbors = "lldp_neighbors"


class OperKindInfo(BaseModel):
    kind: OperKind
    description: str


class OperLldpNeighbor(BaseModel):
    local_interface: str
    #: The local interface by ACEX's identity; None where the node's driver cannot place the name.
    local_interface_identity: InterfaceIdentity | None = None
    remote_device: str
    remote_interface: str = ""
    #: The neighbour's node, when it is in the inventory.
    remote_node_id: int | None = None
    discovery_protocol: str = "lldp"


class OperSnapshotBase(BaseModel):
    node_id: int
    #: The node's hostname.
    node: str | None = None
    collected_at: datetime


class FactsSnapshot(OperSnapshotBase):
    kind: Literal[OperKind.facts] = OperKind.facts
    data: DeviceFacts


class LldpNeighborsSnapshot(OperSnapshotBase):
    kind: Literal[OperKind.lldp_neighbors] = OperKind.lldp_neighbors
    data: list[OperLldpNeighbor]


OperSnapshot = Annotated[FactsSnapshot | LldpNeighborsSnapshot, Field(discriminator="kind")]


class FactsUpload(BaseModel):
    kind: Literal[OperKind.facts] = OperKind.facts
    node_id: int
    data: DeviceFacts


class LldpNeighborsUpload(BaseModel):
    kind: Literal[OperKind.lldp_neighbors] = OperKind.lldp_neighbors
    node_id: int
    data: list[LldpNeighborEntry]


#: What a collector sends: the snapshot of one kind for one node, which replaces the one before it.
OperUpload = Annotated[FactsUpload | LldpNeighborsUpload, Field(discriminator="kind")]


class OperUploadResult(BaseModel):
    node_id: int
    kind: OperKind
    #: False when the snapshot was the same as the one before.
    changed: bool
    collected_at: datetime
