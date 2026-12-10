from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network, IPv6Network
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel
from pydantic.dataclasses import dataclass

from acex_devkit.models.attribute_value import AttributeValue
from acex_devkit.models.container_entry import ContainerEntry
from acex_devkit.models.field_hints import Allowed


class AclProtoclOptions(StrEnum):
    TCP = "tcp"
    UDP = "udp"
    ICMP = "icmp"
    OSPF = "ospf"
    IP = "ip"
    ANY = "any"


@dataclass(frozen=True)
class AddressWildcard:
    address: IPv4Address
    wildcard: IPv4Address

    def __str__(self) -> str:
        return f"{self.address} {self.wildcard}"


def acl_address(address: str, wildcard: str) -> IPv4Network | AddressWildcard:
    mask = int(IPv4Address(wildcard))
    if mask & (mask + 1):  # a contiguous mask is 0..0 followed by 1..1, so mask + 1 clears all of its bits
        return AddressWildcard(address=IPv4Address(address), wildcard=IPv4Address(wildcard))
    return IPv4Network((int(IPv4Address(address)), 32 - mask.bit_length()), strict=False)


class IpAclOptions(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ("sequence_id",)
    description: AttributeValue[str] | None = None
    source_port: AttributeValue[str] | None = None  # e.g., "100-200"
    destination_port: AttributeValue[str] | None = None  # e.g., "300-400"
    # e.g., TCP(6), UDP(17), ICMP(1) # The protocol carried in the IP packet, expressed either as its
    # IP protocol number, or by a defined identity.
    protocol: AttributeValue[AclProtoclOptions] | None = None
    sequence_id: AttributeValue[int] | None = None
    log: AttributeValue[bool] | None = None  # Enable logging for matching packets.
    dscp: AttributeValue[int] | None = None  # Value of diffserv codepoint.
    # e.g., "permit" or "deny" in Cisco or ACCEPT, DROP in Juniper. The hint is the Cisco pair: the Cisco drivers
    # only write these two.
    action: Annotated[AttributeValue[str] | None, Allowed("permit", "deny")] = None


class Ipv4AclEntryAttributes(IpAclOptions):
    derived_fields: ClassVar[tuple[str, ...]] = ("ipv4_acl",)  # placement
    # A prefix, or the address and wildcard mask of a pair that is no prefix (see AddressWildcard).
    source_address: AttributeValue[IPv4Network | AddressWildcard | Literal["any"]] | None = None
    destination_address: AttributeValue[IPv4Network | AddressWildcard | Literal["any"]] | None = None
    ipv4_acl: AttributeValue[str] | None = None  # Reference to the ACL Set this entry belongs to.


class Ipv6AclEntryAttributes(IpAclOptions):
    source_address: AttributeValue[IPv6Network | Literal["any"]] | None = None  # Source IPv6 address prefix.
    destination_address: AttributeValue[IPv6Network | Literal["any"]] | None = None  # Destination IPv6 address prefix.
    ipv6_acl: AttributeValue[str] | None = None  # Reference to the ACL Set this entry belongs to.


class Ipv4AclAttributes(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ("name",)
    name: AttributeValue[str]
    type: AttributeValue[str] = "ipv4_acl"
    acl_entries: dict[str, Ipv4AclEntryAttributes] | None = {}


class Ipv6AclAttributes(ContainerEntry, BaseModel):
    identity_fields: ClassVar[tuple[str, ...]] = ("name",)
    name: AttributeValue[str]
    type: AttributeValue[str] = "ipv6_acl"
    acl_entries: dict[str, Ipv6AclEntryAttributes] | None = {}


class Acl(BaseModel):
    ipv4_acls: dict[str, Ipv4AclAttributes] | None = {}
    ipv6_acls: dict[str, Ipv6AclAttributes] | None = {}
