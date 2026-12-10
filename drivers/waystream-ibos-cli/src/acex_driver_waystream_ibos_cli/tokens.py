"""Values as iBOS writes them."""

import ipaddress
from typing import Any

from acex_devkit.drivers.mapper.tokens import Token
from acex_devkit.exceptions import RenderingError
from acex_devkit.models.acl_model import AddressWildcard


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
    """The interfaces the model has a type for. `downstream0` and sub-contexts such as `ethernet1/12/vid9` don't
    match, and so are reported as unmatched."""

    regex = r"ethernet\d+/\d+|aggregator\d+|vlan\d+|loopback\d+"


class AclAddress(Token):
    """`any`, `host 192.0.2.1` or `198.51.100.0/24`; the switch writes a /32 as a host."""

    regex = r"any|host \d+\.\d+\.\d+\.\d+|\d+\.\d+\.\d+\.\d+/\d+"

    def parse(self, text: str) -> Any:
        return "any" if text == "any" else ipaddress.IPv4Network(text.removeprefix("host "), strict=False)

    def render(self, value: Any) -> str | None:
        if value == "any":
            return "any"
        if isinstance(value, AddressWildcard):
            # Dropping the entry would change what the list lets through, so nothing is written for it.
            raise RenderingError(f"iBOS writes an ACL address as a prefix, and '{value}' is not one")
        network = ipaddress.IPv4Network(value)
        return f"host {network.network_address}" if network.prefixlen == 32 else str(network)


class AclPort(Token):
    """A port number, or a range: `range 1000 2000` is the model's "1000-2000"."""

    regex = r"range \d+ \d+|\d+"

    def parse(self, text: str) -> str:
        return "-".join(text.split()[1:]) if text.startswith("range ") else text

    def render(self, value: Any) -> str | None:
        ports = str(value).split("-")
        if len(ports) > 2 or not all(port.isdigit() for port in ports):
            return None
        return f"range {ports[0]} {ports[1]}" if len(ports) == 2 else ports[0]


class Mbps(Token):
    """A port's speed in Mbit/s; the model counts in kbit/s."""

    regex = r"\d+"

    def parse(self, text: str) -> int:
        return int(text) * 1000

    def render(self, value: Any) -> str | None:
        return str(value // 1000) if value // 1000 in (10, 100, 1000, 2500, 10000) else None
