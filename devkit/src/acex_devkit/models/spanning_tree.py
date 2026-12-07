from typing import Annotated, ClassVar

from pydantic import BaseModel

from acex_devkit.models.attribute_value import AttributeValue
from acex_devkit.models.container_entry import ContainerEntry
from acex_devkit.models.field_hints import Allowed, ValueRange


class SpanningTreeGlobalAttributes(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ()
    # Needs to be defined by user. Default for Cisco is RAPID-PVST and for Juniper it's just RSTP
    # The hint is what the Cisco drivers write (mstp is read as mst); the docs show it, nothing validates it.
    mode: Annotated[AttributeValue[str] | None, Allowed("rapid-pvst", "pvst", "mst")] = None
    bpdu_filter: AttributeValue[bool] | None = None  # Disabled by default
    bpdu_guard: AttributeValue[bool] | None = None  # Disabled by default
    loop_guard: AttributeValue[bool] | None = None  # Disabled by default
    portfast: AttributeValue[bool] | None = None  # Disabled by default. Global setting for access ports.
    bridge_assurance: AttributeValue[bool] | None = None  # Disabled by default. Only supported by MST and PVRST+
    # interfaces: Optional[Dict[str, Reference]] = None


class SpanningTreeModeConfig(BaseModel):
    hello_time: AttributeValue[int] | None = None
    max_age: AttributeValue[int] | None = None
    forward_delay: AttributeValue[int] | None = None
    bridge_priority: AttributeValue[int] | None = None
    hold_count: Annotated[AttributeValue[int] | None, ValueRange(1, 20)] = None  # IOS XE: 1 to 20, default 6


## RSTP
class RstpAttributes(ContainerEntry, SpanningTreeModeConfig):
    identity_fields: ClassVar[tuple[str, ...]] = ()


class RSTPConfig(BaseModel):
    config: RstpAttributes | None = None


### MSTP
class MstpInstanceAttributes(ContainerEntry, SpanningTreeModeConfig):
    identity_fields: ClassVar[tuple[str, ...]] = ("instance_id",)
    instance_id: Annotated[AttributeValue[int], ValueRange(1, 4094)]
    name: AttributeValue[str] | None = None
    vlan: AttributeValue[list[int]] | None = None  # List of VLANs mapped to the MST instance


class MstpAttributes(ContainerEntry, SpanningTreeModeConfig):
    identity_fields: ClassVar[tuple[str, ...]] = ()
    revision: AttributeValue[int] | None = None
    max_hop: Annotated[AttributeValue[int] | None, ValueRange(1, 255)] = None


class MSTPConfig(BaseModel):
    config: MstpAttributes | None = None
    mst_instances: dict[str, MstpInstanceAttributes] | None = {}


### Rapid PVST
class RapidPVSTAttributes(ContainerEntry, SpanningTreeModeConfig):
    identity_fields: ClassVar[tuple[str, ...]] = ("vlan",)
    """
    Docstring for RapidPVSTAttributes
    vlan can be a string or list. Depending on how NED is built it will check wether it's a single
    VLAN or multiple VLANs and then format the data to the correct format
    for the command of the specific vendor.
    For example for Cisco:
    * Single VLAN
        spanning-tree vlan 10 priority 8192
    * Multiple VLANs
        spanning-tree vlan 10-30 priority 8192
    """
    # vlan_id: Optional[AttributeValue[int]] = None  # Single VLAN ID or list of VLANs using Rapid PVST+
    vlan: AttributeValue[int | list[int]] | None = None  # Single VLAN ID or list of VLANs using Rapid PVST+


class RapidPVSTConfig(BaseModel):
    vlan: dict[str, RapidPVSTAttributes] | None = {}


class SpanningTree(BaseModel):
    # The global settings, MST and RSTP are one object each. The instances and the VLANs are collections keyed by name:
    # a collection has to default to {} for a component to be placed in it by name, and None makes it place the object
    # itself, so that only the last one of several survives and the tree no longer validates when read back.
    config: SpanningTreeGlobalAttributes | None = None
    rstp: RSTPConfig | None = RSTPConfig()
    mstp: MSTPConfig | None = MSTPConfig()
    rapidpvst: RapidPVSTConfig | None = RapidPVSTConfig()
