from typing import Annotated, ClassVar

from pydantic import BaseModel

from acex_devkit.models.attribute_value import AttributeValue
from acex_devkit.models.container_entry import ContainerEntry
from acex_devkit.models.field_hints import Allowed
from acex_devkit.models.reference import Reference

ACTIONS = Allowed("permit", "deny")


class PrefixListEntryAttributes(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ("sequence",)
    derived_fields: ClassVar[tuple[str, ...]] = ("prefix_list",)  # placement
    sequence: AttributeValue[int]
    action: Annotated[AttributeValue[str] | None, ACTIONS] = None
    prefix: AttributeValue[str] | None = None  # An IPv4 prefix, `10.0.0.0/8`.
    # With `ge` and `le` the entry matches the prefixes inside `prefix` whose length is in that range.
    ge: AttributeValue[int] | None = None
    le: AttributeValue[int] | None = None
    prefix_list: AttributeValue[str] | None = None  # The list this entry belongs to.


class PrefixListAttributes(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ("name",)
    name: AttributeValue[str]
    description: AttributeValue[str] | None = None
    entries: dict[str, PrefixListEntryAttributes] | None = {}


class RoutePolicyStatementAttributes(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ("sequence",)
    derived_fields: ClassVar[tuple[str, ...]] = ("policy",)  # placement
    sequence: AttributeValue[int]
    action: Annotated[AttributeValue[str] | None, ACTIONS] = None
    match_prefix_list: Reference | None = None  # Routes whose prefix the list permits.
    match_interface: Reference | None = None  # Routes through this interface.
    match_tag: AttributeValue[int] | None = None
    match_metric: AttributeValue[int] | None = None
    set_local_preference: AttributeValue[int] | None = None
    set_metric: AttributeValue[int] | None = None
    set_tag: AttributeValue[int] | None = None
    set_weight: AttributeValue[int] | None = None
    set_next_hop: AttributeValue[str] | None = None  # An IPv4 address.
    policy: AttributeValue[str] | None = None  # The policy this statement belongs to.


class RoutePolicyAttributes(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ("name",)
    name: AttributeValue[str]
    description: AttributeValue[str] | None = None
    statements: dict[str, RoutePolicyStatementAttributes] | None = {}


class RoutingPolicy(BaseModel):
    prefix_lists: dict[str, PrefixListAttributes] | None = {}
    policies: dict[str, RoutePolicyAttributes] | None = {}
