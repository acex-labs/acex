import re
from typing import Any

from acex_devkit.drivers.mapper import Augment, Block, Choice, Context, Item, Line, Mount, Section, Token
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.models.composed_configuration import (
    ComposedConfiguration,
    NetworkInstance,
    Ntp,
    NtpServer,
    Snmp,
    SnmpAuthProtocol,
    SnmpCommunity,
    SnmpPrivProtocol,
    SnmpSecurityLevel,
    SnmpUser,
    SoftwareLoopbackInterface,
    SubInterface,
    SystemConfig,
    TunnelInterface,
)
from acex_devkit.models.ipsec import Ipsec, IpsecChild, IpsecIke, IpsecTunnelAttributes
from acex_devkit.models.logging import RemoteServer
from acex_devkit.models.node_response import NodeInstance

# FortiOS has four syslog settings, each holding one server.
SYSLOG_SLOTS = ("syslogd", "syslogd2", "syslogd3", "syslogd4")

# Saved enabled, this setting asks "Do you want to try to connect now? (y/n)", which empties what is typed after it.
FORTIANALYZER_CLOUD = "config log fortianalyzer-cloud setting"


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


class Secret(Token):
    """A password. FortiOS takes it in clear, quoted, and prints what it keeps as `ENC <blob>`, which is read as the
    blob. A value that would break the line is not written."""

    regex = r'(?:ENC )?(?:"(?:[^"\\]|\\.)*"|\S+)'

    def parse(self, text: str) -> str:
        text = text.removeprefix("ENC ")
        return re.sub(r"\\(.)", r"\1", text[1:-1]) if text.startswith('"') else text

    def render(self, value: Any) -> str | None:
        text = str(value)
        if not text or any(character < " " for character in text):
            return None
        return '"' + re.sub(r"""(["\\])""", r"\\\1", text) + '"'


class LoopbackName(Token):
    """What FortiOS has a loopback called when ACEX names it by its index. A loopback with any other name is not
    one ACEX has an index for, and is left alone."""

    regex = r"loopback\d+"


class VrfId(Token):
    """What FortiOS calls a network instance: a number, where ACEX names the default one `global`. VRF 0 is the
    default one. An instance that has a name and no number is not written."""

    regex = r"\d+"

    def parse(self, text: str) -> str:
        return NetworkInstance.DEFAULT if int(text) == 0 else str(int(text))

    def render(self, value: Any) -> str | None:
        if value == NetworkInstance.DEFAULT:
            return "0"
        return str(value) if str(value).isdigit() else None


class Numbers(Token):
    """Space-separated numbers: `20 21` <-> [20, 21]."""

    regex = r"\d+(?: \d+)*"

    def parse(self, text: str) -> list[int]:
        return [int(word) for word in text.split(" ")]

    def render(self, value: Any) -> str | None:
        return " ".join(str(number) for number in value) if isinstance(value, list) and value else None


class ChildName(Quoted):
    """What FortiOS has a tunnel's child as its phase 2 is called: the name of the tunnel and `-Phase2`. A phase 2
    named otherwise is not one ACEX has a tunnel for, and is left alone."""

    SUFFIX = "-Phase2"
    regex = r'(?:[^"\\]|\\.)+' + SUFFIX

    def parse(self, text: str) -> str:
        return super().parse(text).removesuffix(self.SUFFIX)

    def render(self, value: Any) -> str | None:
        name = super().render(value)
        return None if name is None else name + self.SUFFIX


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


SECURITY_LEVELS = Choice(
    {
        SnmpSecurityLevel.NO_AUTH_NO_PRIV: "no-auth-no-priv",
        SnmpSecurityLevel.AUTH_NO_PRIV: "auth-no-priv",
        SnmpSecurityLevel.AUTH_PRIV: "auth-priv",
    }
)
AUTH_PROTOCOLS = Choice(
    {
        SnmpAuthProtocol.MD5: "md5",
        SnmpAuthProtocol.SHA1: "sha",
        SnmpAuthProtocol.SHA224: "sha224",
        SnmpAuthProtocol.SHA256: "sha256",
        SnmpAuthProtocol.SHA384: "sha384",
        SnmpAuthProtocol.SHA512: "sha512",
    }
)
# FortiOS has no 3DES or AES-192.
PRIV_PROTOCOLS = Choice(
    {SnmpPrivProtocol.DES: "des", SnmpPrivProtocol.AES128: "aes", SnmpPrivProtocol.AES256: "aes256"}
)


class SnmpUserSyntax(Block):
    path = "users"
    component = SnmpUser
    header = Line('edit "{username}"', username=Quoted())
    body = (
        Line("set security-level {security_level}", security_level=SECURITY_LEVELS),
        Line("set auth-proto {auth_protocol}", auth_protocol=AUTH_PROTOCOLS),
        Line("set auth-pwd {auth_password}", auth_password=Secret()),
        Line("set priv-proto {priv_protocol}", priv_protocol=PRIV_PROTOCOLS),
        Line("set priv-pwd {priv_password}", priv_password=Secret()),
    )


class SnmpUsersSyntax(Block):
    path = "system.snmp"
    component = Snmp
    header = Line("config system snmp user")
    single = True
    body = (SnmpUserSyntax(),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return values if values.get("users") else None


class Services(Item):
    """What answers on an interface, kept as the services in alphabetical order. FortiOS shows an interface that
    has none as `unset allowaccess`, which is also how none is written."""

    fields = ("allowaccess",)

    def render(self, values: dict[str, Any]) -> list[str]:
        services = values.get("allowaccess")
        if services is None:
            return []
        return [f"set allowaccess {' '.join(sorted(services))}" if services else "unset allowaccess"]

    def match(self, text: str) -> dict[str, Any] | None:
        if text == "unset allowaccess":
            return {"allowaccess": []}
        return {"allowaccess": sorted(text.split()[2:])} if text.startswith("set allowaccess ") else None


class FortiOSInterfaceSyntax(Augment):
    path = "augments"
    augment = "fortinet_fortios_interface"
    body = (
        Line("set role {role}", role=Choice("lan", "wan", "dmz", "undefined")),
        Line('set interface "{parent}"', parent=Quoted()),
        Services(),
    )


class FortiAnalyzerCloudSyntax(Augment):
    path = "system.logging.config.augments"
    augment = "fortinet_fortios_fortianalyzer_cloud"
    header = Line(FORTIANALYZER_CLOUD)
    single = True
    body = (
        Line("set status {enabled}", enabled=Choice({True: "enable", False: "disable"})),
        Line("set upload-option {upload_option}", upload_option=Choice("realtime", "1-minute", "5-minute")),
    )


def interface_lines(*own: Any) -> tuple:
    """What an interface holds, with the lines only its kind has after the settings only FortiOS has, since a VLAN
    needs its interface before its number."""
    return (
        FortiOSInterfaceSyntax(),
        Mount(
            "set vrf {vrf}",
            at="network_instances.{vrf}.interfaces",
            default={"vrf": NetworkInstance.DEFAULT},
            vrf=VrfId(),
        ),
        *own,
        Line('set description "{description}"', description=Quoted()),
        Line("set ip {ipv4:ipv4_mask}"),
        Line("set status {enabled}", enabled=Choice({True: "up", False: "down"})),
    )


class VlanSyntax(Block):
    """What FortiOS keeps a VLAN interface as: an entry of `type vlan` that has the number of the VLAN and the
    interface it is on."""

    path = "interfaces"
    component = SubInterface
    header = Line('config system interface edit "{name}" vlan', name=Quoted())
    body = interface_lines(Line("set vlanid {vlan_id:int}"))

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"index": position, **fields}


class LoopbackSyntax(Block):
    path = "interfaces"
    component = SoftwareLoopbackInterface
    header = Line('config system interface edit "{name}" loopback', name=LoopbackName())
    body = interface_lines()

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return {**values, "name": f"loopback{values['index']}"}

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"index": int(fields["name"].removeprefix("loopback")), **fields}


class IkeSyntax(Block):
    """What FortiOS holds of a tunnel's IKE in its phase 1. The version comes before the proposals, which an AEAD
    proposal needs it for."""

    path = "ike"
    component = IpsecIke
    body = (
        Line('set interface "{local_interface}"', local_interface=Quoted()),
        Line("set ike-version {version:int}"),
        Line("set proposal {proposals:words}"),
        Line("set dhgrp {dh_groups}", dh_groups=Numbers()),
        Line("set remote-gw {remote_address}"),
        Line("set psksecret {pre_shared_key}", pre_shared_key=Secret()),
    )


class Phase1Syntax(Block):
    path = "tunnels"
    component = IpsecTunnelAttributes
    header = Line('edit "{name}"', name=Quoted())
    body = (IkeSyntax(),)


class Phase1TableSyntax(Block):
    path = "ipsec"
    component = Ipsec
    header = Line("config vpn ipsec phase1-interface")
    single = True
    body = (Phase1Syntax(),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        return values if values.get("tunnels") else None


class ChildSyntax(Block):
    """What FortiOS holds of a tunnel's child in its phase 2."""

    path = "child"
    component = IpsecChild
    body = (
        Line("set proposal {proposals:words}"),
        Line("set dhgrp {dh_groups}", dh_groups=Numbers()),
        Line("set auto-negotiate {auto_negotiate}", auto_negotiate=Choice({True: "enable", False: "disable"})),
    )


class Phase2Syntax(Block):
    """The phase 2 of a tunnel: named after it, and says which phase 1 it belongs to. No child, no phase 2."""

    path = "tunnels"
    component = IpsecTunnelAttributes
    header = Line('edit "{name}"', name=ChildName())
    body = (Line('set phase1name "{name}"', name=Quoted()), ChildSyntax())

    def includes(self, key: str | None, component: IpsecTunnelAttributes) -> bool:
        return component.child is not None and any(value is not None for _, value in component.child)


class Phase2TableSyntax(Block):
    path = "ipsec"
    component = Ipsec
    header = Line("config vpn ipsec phase2-interface")
    single = True
    body = (Phase2Syntax(),)

    def derive(self, values: dict[str, Any], context: Any) -> dict[str, Any] | None:
        tunnels = values.get("tunnels") or {}
        return values if any(Phase2Syntax().includes(key, tunnel) for key, tunnel in tunnels.items()) else None


class TunnelSyntax(Block):
    """What FortiOS keeps an IPsec tunnel's interface as: an entry of `type tunnel` that has the interface it sits on.
    FortiOS makes it with the tunnel's phase 1, and names it for it. Its other end, `remote-ip`, comes after `ip`."""

    path = "interfaces"
    component = TunnelInterface
    header = Line('config system interface edit "{name}" tunnel', name=Quoted())
    body = (*interface_lines(), Line("set remote-ip {remote_ipv4:ipv4_mask}"))

    def complete(self, fields: dict[str, Any], position: int, context: Any) -> dict[str, Any]:
        return {"index": position, **fields}


BLOCKS = [
    SystemGlobalSyntax(),
    SnmpSysinfoSyntax(),
    NtpSyntax(),
    SyslogSyntax(),
    SnmpCommunitiesSyntax(),
    SnmpUsersSyntax(),
    VlanSyntax(),
    LoopbackSyntax(),
    Phase1TableSyntax(),
    Phase2TableSyntax(),
    TunnelSyntax(),
    FortiAnalyzerCloudSyntax(),
]
