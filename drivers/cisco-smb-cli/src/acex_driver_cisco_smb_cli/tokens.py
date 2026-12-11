"""Values as Cisco Business writes them."""

import ipaddress
from typing import Any

from acex_devkit.drivers.mapper.tokens import Token, Vlans
from acex_devkit.models.acl_model import AddressWildcard, acl_address


class Text(Token):
    """Free text, in quotes when it holds spaces: `uplink`, `"to the core"`."""

    regex = r"\".*\"|[^\"\s]+(?: [^\"\s]+)*"

    def parse(self, text: str) -> str:
        return text[1:-1] if len(text) > 1 and text.startswith('"') and text.endswith('"') else text

    def render(self, value: Any) -> str | None:
        text = str(value)
        if '"' in text or "\n" in text:
            return None
        return f'"{text}"' if not text or " " in text else text


class InterfaceName(Token):
    """`GigabitEthernet1`, `Port-Channel1`, and `vlan 10` for the interface of a VLAN."""

    regex = r"vlan \d+|\S+"


class AclAddress(Token):
    """`any`, or a network and its wildcard mask; a host has the mask `0.0.0.0`, there is no `host` keyword."""

    regex = r"any|\d+\.\d+\.\d+\.\d+ \d+\.\d+\.\d+\.\d+"

    def parse(self, text: str) -> Any:
        if text == "any":
            return "any"
        address, wildcard = text.split()
        return acl_address(address, wildcard)

    def render(self, value: Any) -> str | None:
        if value == "any":
            return "any"
        if isinstance(value, AddressWildcard):
            return str(value)
        network = ipaddress.IPv4Network(value)
        return f"{network.network_address} {network.hostmask}"


# The names the switch prints in an ACL instead of these port numbers; a name stands for one number in TCP and UDP.
PORT_NAMES = {
    "echo": 7, "discard": 9, "daytime": 13, "chargen": 19, "ftp-data": 20, "ftp": 21, "telnet": 23, "smtp": 25,
    "time": 37, "nameserver": 42, "whois": 43, "tacacs-ds": 49, "domain": 53, "bootps": 67, "bootpc": 68, "tftp": 69,
    "gopher": 70, "finger": 79, "www": 80, "pop2": 109, "pop3": 110, "sunrpc": 111, "nntp": 119, "ntp": 123,
    "netbios-ns": 137, "netbios-dgm": 138, "snmp": 161, "snmptrap": 162, "xdmcp": 177, "bgp": 179, "irc": 194,
    "biff": 512, "who": 513, "syslog": 514, "lpd": 515, "talk": 517, "rip": 520,
}  # fmt: skip


class AclPort(Token):
    """A port, a range `20-23`, or `any`, which reads as no port."""

    regex = r"\S+"

    def parse(self, text: str) -> str | None:
        return None if text == "any" else str(PORT_NAMES.get(text, text))

    def render(self, value: Any) -> str | None:
        return str(value)


class PrefixLength(Token):
    """A route's destination: `10.0.0.0 /16` <-> "10.0.0.0/16"."""

    regex = r"\S+ /\d+"

    def parse(self, text: str) -> str:
        return text.replace(" ", "")

    def render(self, value: str) -> str | None:
        return str(ipaddress.IPv4Network(value, strict=False)).replace("/", " /")


class Timezone(Token):
    """A zone name and its offset from UTC. The switch writes `CET +1`; the model holds "CET 1", as for IOS."""

    regex = r"\S+ [+-]?\d+(?: \d+)?"

    def parse(self, text: str) -> str:
        zone, hours, *minutes = text.split()
        return " ".join([zone, hours.lstrip("+"), *(m for m in minutes if int(m))])

    def render(self, value: Any) -> str | None:
        zone, hours, *minutes = str(value).split()
        return " ".join([zone.upper(), f"{int(hours):+d}", *minutes])


class VlanId(Vlans):
    """The VLANs of a `vlan 10,20-22` line, one entry each; one entry renders on its own."""

    def render(self, value: Any) -> str | None:
        return super().render(value) if isinstance(value, list) else str(value)


class LacpMode(Token):
    """`on` is a static channel and `auto` is LACP, which the model calls "active". There is no passive mode."""

    regex = "on|auto"
    device = {"on": "on", "active": "auto", "auto": "auto"}

    def parse(self, text: str) -> str:
        return "on" if text == "on" else "active"

    def render(self, value: str) -> str | None:
        return self.device.get(value)


class Mbps(Token):
    """An interface speed in Mbit/s; the model counts in kbit/s."""

    regex = r"\d+"

    def parse(self, text: str) -> int:
        return int(text) * 1000

    def render(self, value: int) -> str | None:
        return str(value // 1000)
