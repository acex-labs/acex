"""Cisco Business CLI syntax for ComposedConfiguration components. Each block renders and parses the same lines.

The text is the one `framing` makes of the switch's: ACL entries are indented, and `vlan-name N X` stands for the
`name X` in the switch's `interface vlan N`. What the switch can't express as declared is left out of a render with
a warning, never written as something less restrictive."""

import ipaddress
import logging
from typing import Any

from acex_devkit.drivers.mapper import Block, Choice, Dispatch, Flag, Keyword, Line, Mount, Multiline
from acex_devkit.models.acl_model import Ipv4AclAttributes, Ipv4AclEntryAttributes
from acex_devkit.models.composed_configuration import (
    ClockConfig,
    DHCPSnoopingAttributes,
    DnsServerAttributes,
    EthernetCsmacdInterface,
    Ieee8023adLagInterface,
    L3IpvlanInterface,
    NtpServer,
    SnmpCommunity,
    SnmpSecurityLevel,
    SnmpServer,
    SshServer,
    StaticRouteNextHop,
    SystemConfig,
    Vlan,
    authenticationUser,
)
from acex_devkit.models.logging import RemoteServer
from acex_devkit.models.spanning_tree import RstpAttributes

from acex_driver_cisco_business_cli.naming import CiscoBusinessContext
from acex_driver_cisco_business_cli.tokens import (
    AclAddress,
    AclPort,
    InterfaceName,
    LacpMode,
    Mbps,
    PrefixLength,
    Text,
    Timezone,
    VlanId,
)

log = logging.getLogger(__name__)


def left_out(what: str, why: str) -> None:
    log.warning(f"{what} is not rendered for Cisco Business: {why}")


def in_default_instance(values: dict[str, Any], what: str) -> bool:
    """The switch has no VRFs. What belongs in another instance would land in the only one it has."""
    if values.get("network_instance") in (None, "global") and values.get("vrf") in (None, "global"):
        return True
    left_out(what, "it is in a network instance other than global")
    return False


class SystemConfigSyntax(Block):
    path = "system.config"
    component = SystemConfig
    body = (
        Line("hostname {hostname}"),
        Line("ip domain name {domain_name}"),
        Line("snmp-server location {location}", location=Text()),
        Line("snmp-server contact {contact}", contact=Text()),
        # There is no `banner motd`.
        Multiline("login_banner", "banner login {delim}", delimiter="^"),
        Line("ip default-gateway {default_gateway}"),
    )

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any]:
        if "^" in (values.get("login_banner") or ""):
            left_out("the login banner", "it holds `^`, which ends a banner")
            return {**values, "login_banner": None}
        return values


class ClockSyntax(Block):
    path = "system.clock.config"
    component = ClockConfig
    preexists = False
    body = (Line("clock timezone {timezone}", timezone=Timezone()),)


class SshSyntax(Block):
    """Only turning the server on is written: turning it off would cut the session that applies it."""

    path = "system.ssh.config"
    component = SshServer
    body = (Flag("enable", on="ip ssh server"),)


class UserSyntax(Block):
    """The switch's own hashes have a scheme the model's hash types don't include, so one is kept without a type."""

    path = "system.aaa.authentication.users"
    header = Line("username {username} password[ encrypted {password_hashed}][ {password}][ privilege {privilege:int}]")
    component = authenticationUser

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"privilege": 1, **fields}  # which the switch doesn't write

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


class SpanningTreeSyntax(Block):
    path = "stp.rstp.config"
    component = RstpAttributes
    preexists = False
    body = (Line("spanning-tree priority {bridge_priority:int}"),)


class DhcpSnoopingSyntax(Block):
    path = "system.dhcp.snooping"
    component = DHCPSnoopingAttributes
    body = (
        Flag("enabled", on="ip dhcp snooping", off="no ip dhcp snooping", default=False),
        Line("ip dhcp snooping vlan {vlans:vlans}"),
    )


class VlanSyntax(Block):
    path = "network_instances.global.vlans"
    key = "vlan_id"
    component = Vlan
    body = (
        Line("vlan {vlan_id}", vlan_id=VlanId()),
        Line("vlan-name {vlan_id:int} {vlan_name}", vlan_name=Text()),
    )

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"name": str(fields["vlan_id"]), **fields}  # the model's own name; the device's is vlan_name

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return None if values.get("vlan_id") == 1 else values  # VLAN 1 is always there


class NameServerSyntax(Block):
    path = "system.dns.dns_servers"
    key = "address"
    component = DnsServerAttributes
    body = (Line("ip name-server {address:words}"),)

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"network_instance": "global", **fields}  # the switch has one

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return values if in_default_instance(values, f"name server {values.get('address')}") else None


class NtpServerSyntax(Block):
    path = "system.ntp.servers"
    header = Line("sntp server {address}")
    component = NtpServer


class LoggingHostSyntax(Block):
    path = "system.logging.remote_servers.servers"
    key = "host"
    component = RemoteServer
    body = (Line("logging host {host}[ port {port:int}]"),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        if values.get("transport") == "tcp":
            left_out(f"log server {values.get('host')}", "only UDP is known")
            return None
        return {**values, "port": None} if values.get("port") == 514 else values


class SnmpCommunitySyntax(Block):
    """Only read-only communities are modelled."""

    path = "system.snmp.communities"
    key = "community"
    component = SnmpCommunity
    body = (Line("snmp-server community {community} ro[ view Default]"),)

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"name": fields["community"], **fields}

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        if values.get("ipv4acl") or values.get("ipv6acl"):
            left_out("an SNMP community with an ACL", "the switch can't restrict a community with an ACL")
            return None
        return values


class SnmpHostSyntax(Block):
    path = "system.snmp.trap_servers"
    key = "address"
    component = SnmpServer
    body = (
        Line(
            "snmp-server host {address} traps version {version} {community}[ udp-port {port:int}]",
            version=Choice(v2c="2c"),
        ),
        Line(
            "snmp-server host {address} traps version {version} {security_level} {username}[ udp-port {port:int}]",
            version=Choice(v3="3"),
            security_level=Choice(
                {
                    SnmpSecurityLevel.NO_AUTH_NO_PRIV: "noauth",
                    SnmpSecurityLevel.AUTH_NO_PRIV: "auth",
                    SnmpSecurityLevel.AUTH_PRIV: "priv",
                }
            ),
        ),
    )

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"network_instance": "global", **fields}  # the switch has one

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        if not in_default_instance(values, f"trap receiver {values.get('address')}"):
            return None
        return {**values, "port": None} if values.get("port") == 162 else values

    def includes(self, key: str | None, component: SnmpServer) -> bool:
        return component.enabled is None or bool(component.enabled.value)


class AclEntry(Line):
    """An entry line. A port the entry doesn't name is written `any`, and `any` reads as not named."""

    def render(self, values: dict[str, Any]) -> list[str]:
        ports = {name: values.get(name) or "any" for name in ("source_port", "destination_port")}
        return super().render({**values, **ports})

    def match(self, text: str) -> dict[str, Any] | None:
        found = super().match(text)
        return None if found is None else {name: value for name, value in found.items() if value is not None}


ACL_END = "[ ace-priority {sequence_id:int}][ {log}]"
ACL_TOKENS = {
    "action": Choice("permit", "deny"),
    "source_address": AclAddress(),
    "destination_address": AclAddress(),
    "log": Keyword("log-input"),
}


class AclEntrySyntax(Block):
    path = "acl_entries"
    key = "sequence_id"
    component = Ipv4AclEntryAttributes
    body = (
        AclEntry(
            "{action} {protocol} {source_address} {source_port} {destination_address} {destination_port}" + ACL_END,
            protocol=Choice("tcp", "udp"),
            source_port=AclPort(),
            destination_port=AclPort(),
            **ACL_TOKENS,
        ),
        # The two last words of an ICMP entry are its type and code, which the model doesn't have.
        Line(
            "{action} {protocol} {source_address} {destination_address} any any" + ACL_END,
            protocol=Choice("icmp"),
            **ACL_TOKENS,
        ),
        Line(
            "{action} {protocol} {source_address} {destination_address}" + ACL_END,
            protocol=Choice("ip", "ospf"),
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
    header = Line("ip access-list extended {name}")
    component = Ipv4AclAttributes
    body = (AclEntrySyntax(),)

    def includes(self, key: str | None, component: Ipv4AclAttributes) -> bool:
        """An ACL is written whole or not at all: without one of its entries it would permit or deny
        something else than declared."""
        syntax = self.body[0]
        for entry in (component.acl_entries or {}).values():
            values = syntax.derive(syntax.values(entry, None), None)
            ported = values.get("source_port") or values.get("destination_port")
            if (
                values.get("dscp") is not None
                or values.get("action") not in ("permit", "deny")
                or (ported and values["protocol"] not in ("tcp", "udp"))
            ):
                left_out(f"ACL {key}", "an entry matches on something the switch's ACL syntax here can't say")
                return False
        return True


class InterfaceSyntax(Block):
    path = "interfaces"
    header = Line("interface {name}", name=InterfaceName())
    component = Dispatch(
        "name",
        {
            r"^vlan \d+$": L3IpvlanInterface,
            r"^Port-Channel\d+$": Ieee8023adLagInterface,
            r"": EthernetCsmacdInterface,
        },
    )
    body = (
        # A VLAN's interface has no description; the VLAN has a name.
        Line("description {description}", only=(EthernetCsmacdInterface, Ieee8023adLagInterface), description=Text()),
        Line("duplex {duplex}", duplex=Choice("full", "half")),
        Line("speed {speed}", speed=Mbps()),
        Flag("enabled", on="no shutdown", off="shutdown", default=True),
        Line("switchport mode {switchport_mode}", switchport_mode=Choice("access", "trunk")),
        Line("switchport access vlan {access_vlan:int}"),
        Line("switchport trunk native vlan {native_vlan:int}"),
        Line("switchport trunk allowed vlan {trunk_allowed_vlans:vlans}"),
        Line("ip address {ipv4:ipv4_mask}"),
        Mount(
            "ip dhcp snooping trust",
            at="system.dhcp.snooping.trust_interfaces",
            only=(EthernetCsmacdInterface, Ieee8023adLagInterface),
        ),
        Line("spanning-tree cost {stp_cost:int}"),
        Line("spanning-tree port-priority {stp_port_priority:int}"),
        # Without a line the switch decides by itself (`spanning-tree portfast auto`).
        Flag("stp_portfast", on="spanning-tree portfast", off="no spanning-tree portfast"),
        Flag(
            "stp_bpdu_guard", on="spanning-tree bpduguard enable", off="spanning-tree bpduguard disable", default=False
        ),
        Line("channel-group {aggregate_id:int} mode {lacp_mode}", lacp_mode=LacpMode()),
    )

    def derive(self, values: dict[str, Any], context: CiscoBusinessContext) -> dict[str, Any] | None:
        """SVIs and port-channels are named by their number, physical ports by their place on the hardware."""
        if values["type"] == "l3ipvlan":
            vlan = values.get("vlan_id")
            return None if vlan is None else {**values, "name": f"vlan {vlan}"}
        if values["type"] == "ieee8023adLag":
            aggregate = values.get("aggregate_id")
            return None if aggregate is None else {**values, "name": f"Port-Channel{aggregate}"}
        if context.naming.known:
            name = context.naming.name(values)
            return None if name is None else {**values, "name": name}
        return values

    def complete(self, fields: dict[str, Any], position: int, context: CiscoBusinessContext) -> dict[str, Any]:
        name, component_type = str(fields["name"]), self.type_for(fields)
        derived: dict[str, Any] = {}
        if component_type is L3IpvlanInterface:
            derived = {"vlan_id": int(name.removeprefix("vlan "))}
        elif component_type is Ieee8023adLagInterface:
            derived = {"aggregate_id": int(name.removeprefix("Port-Channel"))}
        else:
            derived = context.naming.position(name)
        # What a port is without a line saying otherwise: the switch writes none of these.
        defaults: dict[str, Any] = {}
        if component_type is not L3IpvlanInterface:
            defaults = {"switchport_mode": "access", "access_vlan": 1, "native_vlan": 1}
        if component_type is EthernetCsmacdInterface and (speed := context.naming.top_speed(derived)):
            defaults |= {"speed": speed, "duplex": "full"}
        return {"index": position, **defaults, **fields, **derived}


class StaticRouteSyntax(Block):
    path = "network_instances.{vrf:name}.protocols.static_routes.{prefix}.next_hops"
    key = "next_hop"
    implied = {"vrf": "global"}
    component = StaticRouteNextHop
    body = (Line("ip route {prefix} {next_hop}[ metric {metric:int}]", prefix=PrefixLength()),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        try:
            ipaddress.IPv4Network(values["prefix"], strict=False)
        except ValueError:
            return None  # an IPv6 route is written another way
        return values if in_default_instance(values, f"route to {values['prefix']}") else None


BLOCKS = [
    SystemConfigSyntax(),
    ClockSyntax(),
    SshSyntax(),
    UserSyntax(),
    SpanningTreeSyntax(),
    VlanSyntax(),
    DhcpSnoopingSyntax(),
    NameServerSyntax(),
    NtpServerSyntax(),
    LoggingHostSyntax(),
    SnmpCommunitySyntax(),
    SnmpHostSyntax(),
    AclSyntax(),
    InterfaceSyntax(),
    StaticRouteSyntax(),
]
"""In the order they are written: what a line needs comes before it."""
