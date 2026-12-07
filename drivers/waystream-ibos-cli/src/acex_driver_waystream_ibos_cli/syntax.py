"""iBOS syntax for ComposedConfiguration components. Each block renders and parses the same lines.

The text is the one `framing` makes of the switch's: `switchport` lines stand for its `vlan member` and
`vlan untagged` lines. What iBOS can't express as declared is left out of a render with a warning."""

import ipaddress
import logging
from typing import Any

from acex_devkit.drivers.mapper import Block, Choice, Dispatch, Flag, Keyword, Line
from acex_devkit.models.acl_model import Ipv4AclAttributes, Ipv4AclEntryAttributes
from acex_devkit.models.composed_configuration import (
    ClockConfig,
    DnsServerAttributes,
    EthernetCsmacdInterface,
    Ieee8023adLagInterface,
    L3IpvlanInterface,
    NtpServer,
    SnmpCommunity,
    SnmpServer,
    SoftwareLoopbackInterface,
    StaticRouteNextHop,
    SystemConfig,
    authenticationUser,
)
from acex_devkit.models.logging import RemoteServer
from acex_devkit.models.spanning_tree import MstpAttributes, MstpInstanceAttributes

from acex_driver_waystream_ibos_cli.naming import WaystreamContext
from acex_driver_waystream_ibos_cli.tokens import AclAddress, AclPort, InterfaceName, Mbps, Text

log = logging.getLogger(__name__)


def left_out(what: str, why: str) -> None:
    log.warning(f"{what} is not rendered for iBOS: {why}")


def in_default_instance(values: dict[str, Any], what: str) -> bool:
    """Only the main routing table is handled. What belongs elsewhere would land in it."""
    if values.get("network_instance") in (None, "global") and values.get("vrf") in (None, "global"):
        return True
    left_out(what, "it is in a network instance other than global")
    return False


class SystemConfigSyntax(Block):
    path = "system.config"
    component = SystemConfig
    body = (
        Line("hostname {hostname}"),
        Line("ip domain-name {domain_name}"),
        Line("snmp mib system location {location}", location=Text()),
        Line("snmp mib system contact {contact}", contact=Text()),
    )


class ClockSyntax(Block):
    """A zone's name (`CET`, `Europe/Stockholm`) or an offset in hours."""

    path = "system.clock.config"
    component = ClockConfig
    preexists = False
    body = (Line("clock timezone {timezone}"),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any]:
        # "CET 1", as declared for Cisco: iBOS knows the zone's offset by its name.
        zone = str(values.get("timezone") or "").split()
        return {**values, "timezone": zone[0] if zone else None}


class UserSyntax(Block):
    """A user is up to two lines, its password and its privilege. Privilege `admin` is the model's 15 and `user`,
    which the switch does not write, its 1. The switch's hashes are crypt(3) ones, kept without a type."""

    path = "system.aaa.authentication.users"
    key = "username"
    component = authenticationUser
    body = (
        Line("username {username} password {password_hashed} encrypted"),
        Line("username {username} password {password}"),
        Line("username {username} privilege {privilege}", privilege=Choice({15: "admin", 1: "user"})),
    )

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"name": fields["username"], "privilege": 1, **fields}

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        if values.get("password_hash_type") is not None:
            left_out(f"user {values['username']}", "its password hash is of another platform's type")
            return None
        if values.get("password_hashed"):
            return {**values, "password": None}
        if values.get("password"):
            return values
        left_out(f"user {values['username']}", "it has no password")
        return None


class NameServerSyntax(Block):
    path = "system.dns.dns_servers"
    key = "address"
    component = DnsServerAttributes
    body = (Line("ip name-server {address}"),)

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"network_instance": "global", **fields}

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return values if in_default_instance(values, f"name server {values.get('address')}") else None


class NtpServerSyntax(Block):
    path = "system.ntp.servers"
    header = Line("ntp server {address}")
    component = NtpServer


class LoggingHostSyntax(Block):
    path = "system.logging.remote_servers.servers"
    key = "host"
    component = RemoteServer
    body = (Line("logging server {host}"),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        if values.get("transport") == "tcp" or values.get("port") not in (None, 514):
            left_out(f"log server {values.get('host')}", "only UDP on port 514 is known")
            return None
        return values


class MstSyntax(Block):
    """The region's name has no place in the model."""

    path = "stp.mstp.config"
    component = MstpAttributes
    preexists = False
    body = (
        Line("mst priority {bridge_priority:int}"),
        Line("mst hello-time {hello_time:int}"),
        Line("mst forward-time {forward_delay:int}"),
        Line("mst max-age {max_age:int}"),
        Line("mst transmit-holdcount {hold_count:int}"),
        Line("mst max-hops {max_hop:int}"),
        Line("mst revision {revision:int}"),
    )


class MstInstanceSyntax(Block):
    path = "stp.mstp.mst_instances"
    key = "instance_id"
    component = MstpInstanceAttributes
    body = (
        Line("mst instance {instance_id:int} vlan {vlan:vlans}"),
        Line("mst instance {instance_id:int} priority {bridge_priority:int}"),
    )

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"name": str(fields["instance_id"]), **fields}


class SnmpCommunitySyntax(Block):
    """Only read-only communities are modelled."""

    path = "system.snmp.communities"
    key = "community"
    component = SnmpCommunity
    body = (Line("snmp-community {community}"),)

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"name": fields["community"], **fields}

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        if values.get("ipv4acl") or values.get("ipv6acl"):
            left_out("an SNMP community with an ACL", "iBOS can't restrict one community with an ACL")
            return None
        return values


class SnmpHostSyntax(Block):
    """SNMP v2c traps. A v3 receiver needs a password on its line, which the model doesn't have."""

    path = "system.snmp.trap_servers"
    key = "address"
    component = SnmpServer
    body = (Line("snmp-notify {address} community {community}[ udp-port {port:int}]"),)

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"version": "v2c", "network_instance": "global", **fields}

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        if not in_default_instance(values, f"trap receiver {values.get('address')}"):
            return None
        if values.get("version") not in (None, "v2c"):
            left_out(f"trap receiver {values.get('address')}", "only SNMP v2c is modelled")
            return None
        return {**values, "port": None} if values.get("port") == 162 else values

    def includes(self, key: str | None, component: SnmpServer) -> bool:
        return component.enabled is None or bool(component.enabled.value)


ACL_END = "[ dscp {dscp:int}][ {log}]"
ACL_TOKENS = {
    "action": Choice("permit", "deny"),
    "source_address": AclAddress(),
    "destination_address": AclAddress(),
    "log": Keyword("log"),
}


class AclEntrySyntax(Block):
    path = "acl_entries"
    key = "sequence_id"
    component = Ipv4AclEntryAttributes
    body = (
        Line(
            "seq {sequence_id:int} {action} {protocol} {source_address}[ {source_port}]"
            " {destination_address}[ {destination_port}]" + ACL_END,
            protocol=Choice("tcp", "udp"),
            source_port=AclPort(),
            destination_port=AclPort(),
            **ACL_TOKENS,
        ),
        Line(
            "seq {sequence_id:int} {action} {protocol} {source_address} {destination_address}" + ACL_END,
            protocol=Choice("ip", "icmp"),
            **ACL_TOKENS,
        ),
        # OSPF is IP protocol 89.
        Line(
            "seq {sequence_id:int} {action} ip {source_address} {destination_address} protocol {protocol}" + ACL_END,
            protocol=Choice(ospf="89"),
            **ACL_TOKENS,
        ),
    )

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any]:
        return {
            **values,
            "protocol": "ip" if values.get("protocol") in (None, "any") else values["protocol"],
            "source_address": values.get("source_address") or "any",
            "destination_address": values.get("destination_address") or "any",
        }


class AclSyntax(Block):
    path = "acl.ipv4_acls"
    header = Line("access-list {name}")
    component = Ipv4AclAttributes
    body = (AclEntrySyntax(),)

    def includes(self, key: str | None, component: Ipv4AclAttributes) -> bool:
        """An ACL is written whole or not at all: without one of its entries it would permit or deny
        something else than declared."""
        syntax = self.body[0]
        for entry in (component.acl_entries or {}).values():
            values = syntax.derive(syntax.values(entry, None), None)
            ports = [port for port in (values.get("source_port"), values.get("destination_port")) if port]
            if (
                values.get("sequence_id") is None
                or values.get("action") not in ("permit", "deny")
                or (ports and values["protocol"] not in ("tcp", "udp"))
                or any(AclPort().render(port) is None for port in ports)
            ):
                left_out(f"ACL {key}", "an entry says something iBOS's ACL syntax here can't")
                return False
        return True


class InterfaceSyntax(Block):
    path = "interfaces"
    header = Line("interface {name}", name=InterfaceName())
    component = Dispatch(
        "name",
        {
            r"^vlan\d+$": L3IpvlanInterface,
            r"^loopback\d+$": SoftwareLoopbackInterface,
            r"^aggregator\d+$": Ieee8023adLagInterface,
            r"": EthernetCsmacdInterface,
        },
    )
    body = (
        Line("description {description}", description=Text()),
        # Without a line the port negotiates (`media auto`), which the switch doesn't write.
        Line("media {speed}-{duplex}", only=EthernetCsmacdInterface, speed=Mbps(), duplex=Choice("full", "half")),
        Line("ip address {ipv4:ipv4_mask}"),
        # Every interface is shut down until a line says otherwise.
        Flag("enabled", on="no shutdown", off="shutdown", default=False),
        Line("switchport mode {switchport_mode}", switchport_mode=Choice("access", "trunk")),
        Line("switchport access vlan {access_vlan:int}"),
        Line("switchport trunk allowed vlan {trunk_allowed_vlans:vlans}"),
        Line("switchport trunk native vlan {native_vlan:int}"),
        # `join` is LACP's active mode, the only one an iBOS aggregator has.
        Line(
            "port aggregator {lacp_mode} aggregator{aggregate_id:int}",
            only=EthernetCsmacdInterface,
            lacp_mode=Choice(active="join"),
        ),
        # Spanning tree is off until `spanning-tree enable` is on the port, which the model has no field for.
        # Taking BPDU guard away takes the edge port with it, so it is written first.
        Flag(
            "stp_bpdu_guard",
            on="spanning-tree edgeport bpdu-guard enable",
            off="no spanning-tree edgeport bpdu-guard enable",
            default=False,
        ),
        Flag("stp_portfast", on="spanning-tree edgeport", off="no spanning-tree edgeport", default=False),
        Line("spanning-tree instance default priority {stp_port_priority:int}"),
        Line("spanning-tree instance default path-cost {stp_cost:int}"),
    )

    def derive(self, values: dict[str, Any], context: WaystreamContext) -> dict[str, Any] | None:
        """VLAN interfaces are named by their VLAN, aggregators by their number, physical ports by their place on
        the hardware."""
        if values["type"] == "ieee8023adLag":
            aggregate = values.get("aggregate_id")
            return None if aggregate is None else {**values, "name": f"aggregator{aggregate}"}
        if values["type"] == "ethernetCsmacd" and values.get("aggregate_id") is not None:
            if values.get("lacp_mode") not in (None, "active") or values.get("lacp_enabled") is False:
                left_out(f"link aggregation of {values.get('name')}", "an iBOS aggregator runs LACP actively")
                values = {**values, "aggregate_id": None}
            else:
                values = {**values, "lacp_mode": "active"}
        if values["type"] == "l3ipvlan":
            vlan = values.get("vlan_id")
            return None if vlan is None else {**values, "name": f"vlan{vlan}"}
        if values["type"] == "softwareLoopback":
            name = str(values["name"])
            return {**values, "name": name if name.startswith("loopback") else f"loopback{values.get('index') or 0}"}
        if values.get("speed") is None and values.get("duplex") is not None:
            left_out(f"duplex of {values.get('name')}", "iBOS sets it together with a speed")
        elif values.get("speed") is not None:
            if values.get("duplex") == "auto":
                left_out(f"speed of {values.get('name')}", "iBOS negotiates both speed and duplex, or neither")
            values = {**values, "duplex": values.get("duplex") or "full"}
        name = context.naming.name(values)
        return None if name is None else {**values, "name": name}

    def complete(self, fields: dict[str, Any], position: int, context: WaystreamContext) -> dict[str, Any]:
        name, component_type = str(fields["name"]), self.type_for(fields)
        derived: dict[str, Any] = {}
        if component_type is L3IpvlanInterface:
            derived = {"vlan_id": int(name.removeprefix("vlan"))}
        elif component_type is SoftwareLoopbackInterface:
            derived = {"index": int(name.removeprefix("loopback"))}
        elif component_type is Ieee8023adLagInterface:
            derived = {"aggregate_id": int(name.removeprefix("aggregator"))}
        else:
            derived = context.naming.position(name)
        return {"index": position, **fields, **derived}


class StaticRouteSyntax(Block):
    path = "network_instances.{vrf:name}.protocols.static_routes.{prefix}.next_hops"
    key = "next_hop"
    implied = {"vrf": "global"}
    component = StaticRouteNextHop
    # The last number is the administrative distance.
    body = (Line("ip route {prefix} {next_hop}[ {metric:int}]"),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        try:
            ipaddress.IPv4Network(values["prefix"], strict=False)
        except ValueError:
            return None  # an IPv6 route is written another way
        return values if in_default_instance(values, f"route to {values['prefix']}") else None


BLOCKS = [
    SystemConfigSyntax(),
    ClockSyntax(),
    UserSyntax(),
    NameServerSyntax(),
    NtpServerSyntax(),
    LoggingHostSyntax(),
    SnmpCommunitySyntax(),
    SnmpHostSyntax(),
    AclSyntax(),
    MstSyntax(),
    MstInstanceSyntax(),
    InterfaceSyntax(),
    StaticRouteSyntax(),
]
"""In the order they are written: what a line needs comes before it."""
