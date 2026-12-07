from acex_devkit.configdiffer import Diff
from acex_devkit.drivers import Codec
from acex_devkit.drivers.mapper import Mapper
from acex_devkit.models.codec_result import (
    ParseMetadata,
    ParseResult,
    RenderMetadata,
    RenderResult,
    Span,
    UnmatchedLine,
)
from acex_devkit.models.composed_configuration import ComposedConfiguration, Vlan
from acex_devkit.models.node_response import NodeInstance

from acex_driver_waystream_ibos_cli import framing
from acex_driver_waystream_ibos_cli.naming import WaystreamContext
from acex_driver_waystream_ibos_cli.normalizer import WaystreamIBOSNormalizer
from acex_driver_waystream_ibos_cli.patch import WaystreamIBOSPatch
from acex_driver_waystream_ibos_cli.syntax import BLOCKS


class WaystreamIBOSCodec(Codec[str]):
    """iBOS CLI syntax. iBOS has no list of VLANs and no VLAN names: a VLAN exists on the ports that are its
    members, and a parse lists those."""

    mapper = Mapper(BLOCKS, indent=" ", separator="")
    normalizer = WaystreamIBOSNormalizer()

    def render(self, config: ComposedConfiguration, node: NodeInstance) -> RenderResult[str]:
        result = self.mapper.render(config, WaystreamContext(node))
        payload, numbers = framing.write(result.payload)
        spans = []
        for span in result.metadata.spans:
            moved = [n for old in range(span.start, span.end + 1) for n in numbers.get(old, [])]
            if moved:
                spans.append(Span(start=min(moved), end=max(moved), path=span.path))
        return RenderResult(payload=payload, metadata=RenderMetadata(spans=spans))

    def parse(self, raw: str, node: NodeInstance) -> ParseResult:
        """Spans and unmatched lines are those of the normalized configuration, which is what is stored."""
        read = framing.read(self.normalize(raw))
        result = self.mapper.parse(read.text, WaystreamContext(node))
        self.add_member_vlans(result.configuration)
        unmatched = [
            UnmatchedLine(line=read.original(u.line), parents=[read.original(parent) for parent in u.parents])
            for u in result.metadata.unmatched
        ]
        spans = [read.span(span) for span in result.metadata.spans]
        return ParseResult(configuration=result.configuration, metadata=ParseMetadata(spans=spans, unmatched=unmatched))

    @staticmethod
    def add_member_vlans(config: ComposedConfiguration) -> None:
        found: set[int] = set()
        for interface in config.interfaces.values():
            for name in ("access_vlan", "native_vlan", "trunk_allowed_vlans"):
                if value := getattr(interface, name, None):
                    found |= set(value.value) if isinstance(value.value, list) else {value.value}
        vlans = config.network_instances["global"].vlans
        for vlan_id in sorted(found):
            vlans[str(vlan_id)] = Vlan(name=str(vlan_id), vlan_id=vlan_id, network_instance="global")

    def render_patch(self, diff: Diff, node: NodeInstance) -> RenderResult[str]:
        connections = getattr(node, "management_connections", None) or []
        management = {connection.target_ip for connection in connections if connection.target_ip}
        patch = WaystreamIBOSPatch(self.mapper, diff, WaystreamContext(node), management).render()
        payload, _ = framing.write(patch.payload)
        return RenderResult(payload=payload, metadata=RenderMetadata(unrendered=patch.metadata.unrendered))

    def normalize(self, raw: str) -> str:
        return self.normalizer.normalize(raw).config

    def mask(self, raw: str) -> str:
        return self.normalizer.mask(raw).config
