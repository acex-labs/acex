import re
from typing import Any

from acex_devkit.drivers.mapper import Block, Choice, Context, Item, Line, Section, Token
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.models.composed_configuration import (
    ComposedConfiguration,
    Ntp,
    NtpServer,
    Snmp,
    SnmpCommunity,
    SystemConfig,
)
from acex_devkit.models.logging import RemoteServer
from acex_devkit.models.node_response import NodeInstance

# FortiOS has four syslog settings, each holding one server.
SYSLOG_SLOTS = ("syslogd", "syslogd2", "syslogd3", "syslogd4")


class FortiOSContext(Context):
    """FortiOS numbers the entries of a table, and has four syslog settings, where a declared entry has a name. A full
    render, given the tree it writes as `declared`, numbers them in the order they are declared. A patch leaves it out
    and names each from what the device has."""

    def __init__(self, node: NodeInstance | None, declared: ComposedConfiguration | None = None):
        super().__init__(node)
        self.declared = declared

    def position(self, path: str, name: str) -> int | None:
        """Where `name` stands among the declared entries at `path`."""
        if self.declared is None:
            return None
        return list(Tree.walk(self.declared, tuple(path.split("."))) or {}).index(name)


class Quoted(Token):
    """A string FortiOS keeps in double quotes, with quotes and backslashes escaped. An empty string, and one that
    would break the line, is not written."""

    regex = r'(?:[^"\\]|\\.)+'

    def parse(self, text: str) -> str:
        return re.sub(r"\\(.)", r"\1", text)

    def render(self, value: Any) -> str | None:
        text = str(value)
        if not text or any(character < " " and character != "\t" for character in text):
            return None
        return re.sub(r"""([\\"'])""", r"\\\1", text)


class SyslogMode(Token):
    """TCP is what FortiOS calls `reliable`; its older `legacy-reliable` is TCP too and is only read."""

    regex = r"udp|reliable|legacy-reliable"

    def parse(self, text: str) -> str:
        return "udp" if text == "udp" else "tcp"

    def render(self, value: str) -> str | None:
        return {"udp": "udp", "tcp": "reliable"}.get(value)


def numbered(values: dict[str, Any], context: FortiOSContext, path: str) -> dict[str, Any]:
    """A table entry's number. `edit 0`, for an entry without one, has FortiOS give it the next free number."""
    key = str(values["id"])
    if key.isdigit():
        return {**values, "id": int(key)}
    position = context.position(path, key)
    return {**values, "id": 0 if position is None else position + 1}


class SystemGlobalSyntax(Block):
    path = "system.config"
    component = SystemConfig
    header = Line("config system global")
    single = True
    body = (Line('set hostname "{hostname}"', hostname=Quoted()),)


class SnmpSysinfoSyntax(Block):
    """The system's contact and location, which FortiOS keeps with SNMP."""

    path = "system.config"
    component = SystemConfig
    header = Line("config system snmp sysinfo")
    single = True
    body = (
        Line('set contact-info "{contact}"', contact=Quoted()),
        Line('set location "{location}"', location=Quoted()),
    )

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return values if values.get("contact") or values.get("location") else None


class CustomNtpServers(Item):
    """`set type custom`, without which FortiOS does not use the servers listed. Written only when there are some."""

    def render(self, values: dict[str, Any]) -> list[str]:
        return ["set type custom"] if values.get("servers") else []

    def match(self, text: str) -> dict[str, Any] | None:
        return {} if text == "set type custom" else None


class NtpServerSyntax(Block):
    path = "servers"
    component = NtpServer
    header = Line("edit {id:int}")
    body = (
        Line('set server "{address}"', address=Quoted()),
        Line("set ntpv3 {version}", version=Choice({3: "enable", 4: "disable"})),
    )

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"address": "", **fields}

    def derive(self, values: dict[str, Any], context: FortiOSContext) -> dict[str, Any] | None:
        return numbered(values, context, "system.ntp.servers")


class NtpSyntax(Block):
    path = "system.ntp"
    component = Ntp
    header = Line("config system ntp")
    single = True
    body = (
        CustomNtpServers(),
        Section("config ntpserver", body=(NtpServerSyntax(),)),
    )

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return values if values.get("servers") else None


class SyslogSyntax(Block):
    path = "system.logging.remote_servers.servers"
    component = RemoteServer
    header = Line("config log {slot} setting", slot=Choice(*SYSLOG_SLOTS))
    body = (
        Line("set status enable"),
        Line('set server "{host}"', host=Quoted()),
        Line("set port {port:int}"),
        Line("set mode {transport}", transport=SyslogMode()),
        Line('set source-ip "{source_address}"', source_address=Quoted()),
    )

    def derive(self, values: dict[str, Any], context: FortiOSContext) -> dict[str, Any] | None:
        if not values.get("host"):
            return None
        if values["slot"] in SYSLOG_SLOTS:
            return values
        position = context.position(self.path, values["slot"]) or 0
        return {**values, "slot": SYSLOG_SLOTS[position]} if position < len(SYSLOG_SLOTS) else None


class SnmpCommunitySyntax(Block):
    path = "communities"
    component = SnmpCommunity
    header = Line("edit {id:int}")
    body = (Line('set name "{community}"', community=Quoted()),)

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"name": str(fields["id"]), **fields}

    def derive(self, values: dict[str, Any], context: FortiOSContext) -> dict[str, Any] | None:
        return numbered(values, context, "system.snmp.communities") if values.get("community") else None


class SnmpCommunitiesSyntax(Block):
    path = "system.snmp"
    component = Snmp
    header = Line("config system snmp community")
    single = True
    body = (SnmpCommunitySyntax(),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return values if values.get("communities") else None


BLOCKS = [
    SystemGlobalSyntax(),
    SnmpSysinfoSyntax(),
    NtpSyntax(),
    SyslogSyntax(),
    SnmpCommunitiesSyntax(),
]
