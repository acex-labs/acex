from acex_devkit.configdiffer import Diff
from acex_devkit.drivers import Codec
from acex_devkit.drivers.mapper import Mapper
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.exceptions import RenderingError
from acex_devkit.models.codec_result import ParseResult, RenderResult
from acex_devkit.models.composed_configuration import (
    ComposedConfiguration,
    NetworkInstance,
    SubInterface,
    TunnelInterface,
    Vlan,
)
from acex_devkit.models.node_response import NodeInstance
from acex_devkit.models.reference import Reference

from acex_driver_fortinet_fortios_cli import framing, ipsec
from acex_driver_fortinet_fortios_cli.normalizer import FortinetFortiOSNormalizer
from acex_driver_fortinet_fortios_cli.patch import SYSLOG_SERVERS, FortinetFortiOSPatch
from acex_driver_fortinet_fortios_cli.syntax import BLOCKS, FortiOSContext


class FortinetFortiOSCodec(Codec[str]):
    """FortiOS CLI syntax. Render and parse share one Mapper, so the two directions cannot drift apart.

    FortiOS nests by indentation like the mapper does, but four spaces a level where the mapper takes a one
    character indent, and it closes every `config` with `end` and every `edit` with `next`, which the mapper knows
    nothing of. `render` reframes what the mapper wrote and `parse` what it is about to read (see `framing`),
    moving the spans of both so they still point at the right lines.

    A patch is the mapper's as FortiOS takes it (see `patch`), framed like a render."""

    mapper = Mapper(BLOCKS, indent=" ")
    normalizer = FortinetFortiOSNormalizer()

    def render(self, config: ComposedConfiguration, node: NodeInstance) -> RenderResult[str]:
        self.refuse(ipsec.problems(config))
        rendered = self.mapper.render(config, FortiOSContext(node, declared=config))
        layout = framing.insert(rendered.payload)
        spans = [layout.span(span) for span in rendered.metadata.spans]
        return RenderResult(payload=layout.text, metadata=rendered.metadata.model_copy(update={"spans": spans}))

    def parse(self, raw: str, node: NodeInstance) -> ParseResult:
        layout = framing.remove(self.normalize(raw))
        parsed = self.mapper.parse(layout.text, FortiOSContext(node))
        unused = self.drop_unused_syslog_settings(parsed.configuration)
        self.add_member_vlans(parsed.configuration)
        self.add_tunnel_references(parsed.configuration)
        spans = [
            layout.span(span) for span in parsed.metadata.spans if span.path[: len(SYSLOG_SERVERS) + 1] not in unused
        ]
        unmatched = [framing.reframe(entry) for entry in parsed.metadata.unmatched]
        metadata = parsed.metadata.model_copy(update={"spans": spans, "unmatched": unmatched})
        return parsed.model_copy(update={"metadata": metadata})

    def render_patch(self, diff: Diff, node: NodeInstance) -> RenderResult[str]:
        if diff.desired is not None:
            self.refuse(ipsec.problems(diff.desired, ipsec.touched(diff), ipsec.tunnels_after(diff)))
        patch = FortinetFortiOSPatch(self.mapper, diff, FortiOSContext(node)).render()
        return RenderResult(payload=framing.insert(patch.payload).text, metadata=patch.metadata)

    @staticmethod
    def refuse(problems: list[str]) -> None:
        """Send nothing at all when FortiOS would refuse a line: it answers line by line, and what came before stays."""
        if problems:
            raise RenderingError("FortiOS cannot take this configuration:\n  - " + "\n  - ".join(problems))

    @staticmethod
    def add_tunnel_references(config: ComposedConfiguration) -> None:
        """A tunnel interface is the interface of the IPsec tunnel that has its name."""
        for name, interface in config.interfaces.items():
            if isinstance(interface, TunnelInterface) and name in (config.ipsec.tunnels or {}):
                interface.ipsec_tunnel = Reference(pointer=f"ipsec.tunnels.{name}")

    @staticmethod
    def drop_unused_syslog_settings(config: ComposedConfiguration) -> list[list[str]]:
        """FortiOS always holds its four syslog settings. One with no server, which is what a disabled one shows, is
        no server. Returns the paths dropped."""
        servers = Tree.walk(config, tuple(SYSLOG_SERVERS)) or {}
        unused = [key for key, server in servers.items() if server.host is None]
        for key in unused:
            del servers[key]
        return [[*SYSLOG_SERVERS, key] for key in unused]

    @staticmethod
    def add_member_vlans(config: ComposedConfiguration) -> None:
        """FortiOS has no table of VLANs: a VLAN is the number a VLAN interface carries. So the VLANs the default
        network instance has are those the VLAN interfaces are on."""
        vlans = config.network_instances[NetworkInstance.DEFAULT].vlans
        for interface in config.interfaces.values():
            if isinstance(interface, SubInterface) and interface.vlan_id is not None:
                vlan_id = interface.vlan_id.value
                vlans[str(vlan_id)] = Vlan(name=str(vlan_id), vlan_id=vlan_id, network_instance=NetworkInstance.DEFAULT)

    def normalize(self, raw: str) -> str:
        return self.normalizer.normalize(raw).config

    def mask(self, raw: str) -> str:
        return self.normalizer.mask(raw).config
