"""iBOS syntax for ComposedConfiguration components. Each block renders and parses the same lines.

The text is the one `framing` makes of the switch's: `switchport` lines stand for its `vlan member` and
`vlan untagged` lines. What iBOS can't express as declared is left out of a render with a warning."""

import ipaddress
import logging
from typing import Any

from acex_devkit.drivers.mapper import Block, Choice, Dispatch, Flag, Line
from acex_devkit.models.composed_configuration import (
    ClockConfig,
    DnsServerAttributes,
    EthernetCsmacdInterface,
    L3IpvlanInterface,
    NtpServer,
    SoftwareLoopbackInterface,
    StaticRouteNextHop,
    SystemConfig,
    authenticationUser,
)
from acex_devkit.models.logging import RemoteServer

from acex_driver_waystream_ibos.naming import WaystreamContext
from acex_driver_waystream_ibos.tokens import InterfaceName, Text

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


class InterfaceSyntax(Block):
    path = "interfaces"
    header = Line("interface {name}", name=InterfaceName())
    component = Dispatch(
        "name",
        {
            r"^vlan\d+$": L3IpvlanInterface,
            r"^loopback\d+$": SoftwareLoopbackInterface,
            r"": EthernetCsmacdInterface,
        },
    )
    body = (
        Line("description {description}", description=Text()),
        Line("ip address {ipv4:ipv4_mask}"),
        # Every interface is shut down until a line says otherwise.
        Flag("enabled", on="no shutdown", off="shutdown", default=False),
        Line("switchport mode {switchport_mode}", switchport_mode=Choice("access", "trunk")),
        Line("switchport access vlan {access_vlan:int}"),
        Line("switchport trunk allowed vlan {trunk_allowed_vlans:vlans}"),
        Line("switchport trunk native vlan {native_vlan:int}"),
    )

    def derive(self, values: dict[str, Any], context: WaystreamContext) -> dict[str, Any] | None:
        """VLAN interfaces are named by their VLAN, physical ports by their place on the hardware."""
        if values["type"] == "l3ipvlan":
            vlan = values.get("vlan_id")
            return None if vlan is None else {**values, "name": f"vlan{vlan}"}
        if values["type"] == "softwareLoopback":
            name = str(values["name"])
            return {**values, "name": name if name.startswith("loopback") else f"loopback{values.get('index') or 0}"}
        name = context.naming.name(values)
        return None if name is None else {**values, "name": name}

    def complete(self, fields: dict[str, Any], position: int, context: WaystreamContext) -> dict[str, Any]:
        name, component_type = str(fields["name"]), self.type_for(fields)
        derived: dict[str, Any] = {}
        if component_type is L3IpvlanInterface:
            derived = {"vlan_id": int(name.removeprefix("vlan"))}
        elif component_type is SoftwareLoopbackInterface:
            derived = {"index": int(name.removeprefix("loopback"))}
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
    InterfaceSyntax(),
    StaticRouteSyntax(),
]
"""In the order they are written: what a line needs comes before it."""
