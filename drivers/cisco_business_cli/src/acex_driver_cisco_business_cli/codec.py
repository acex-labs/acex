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
from acex_devkit.models.composed_configuration import (
    ComposedConfiguration,
    EthernetCsmacdInterface,
    Ieee8023adLagInterface,
)
from acex_devkit.models.node_response import NodeInstance

from acex_driver_cisco_business_cli import framing
from acex_driver_cisco_business_cli.naming import CiscoBusinessContext
from acex_driver_cisco_business_cli.normalizer import CiscoBusinessNormalizer
from acex_driver_cisco_business_cli.patch import CiscoBusinessPatch
from acex_driver_cisco_business_cli.syntax import BLOCKS, InterfaceSyntax


class CiscoBusinessCodec(Codec[str]):
    """Cisco Business CLI syntax. The switch writes only what differs from its defaults, so a parse on a node adds
    the ports its hardware has that the configuration says nothing about."""

    mapper = Mapper(BLOCKS, indent=" ", separator="!")
    normalizer = CiscoBusinessNormalizer()

    def render(self, config: ComposedConfiguration, node: NodeInstance) -> RenderResult[str]:
        result = self.mapper.render(config, CiscoBusinessContext(node))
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
        context = CiscoBusinessContext(node)
        result = self.mapper.parse(read.text, context)
        self.add_unwritten_interfaces(result.configuration, context)
        unmatched = [
            UnmatchedLine(line=read.original(u.line), parents=[read.original(parent) for parent in u.parents])
            for u in result.metadata.unmatched
        ]
        spans = [read.span(span) for span in result.metadata.spans]
        return ParseResult(configuration=result.configuration, metadata=ParseMetadata(spans=spans, unmatched=unmatched))

    @staticmethod
    def add_unwritten_interfaces(config: ComposedConfiguration, context: CiscoBusinessContext) -> None:
        """A port or port-channel left at its defaults has no section, but it is there."""
        syntax = InterfaceSyntax()

        def add(component_type: type, name: str) -> None:
            if name not in config.interfaces:
                position = len(config.interfaces)
                config.interfaces[name] = syntax.create(component_type, {"name": name}, position, context)

        for slot in context.naming.slots:
            position = {"module_index": slot.module_index, "index": slot.index}
            add(EthernetCsmacdInterface, context.naming.name(position))
        members = (getattr(port, "aggregate_id", None) for port in list(config.interfaces.values()))
        for aggregate in sorted({member.value for member in members if member is not None}):
            add(Ieee8023adLagInterface, f"Port-Channel{aggregate}")

    def render_patch(self, diff: Diff, node: NodeInstance) -> RenderResult[str]:
        connections = getattr(node, "management_connections", None) or []
        management = {connection.target_ip for connection in connections if connection.target_ip}
        patch = CiscoBusinessPatch(self.mapper, diff, CiscoBusinessContext(node), management).render()
        payload, _ = framing.write(patch.payload)
        return RenderResult(payload=payload, metadata=RenderMetadata(unrendered=patch.metadata.unrendered))

    def normalize(self, raw: str) -> str:
        return self.normalizer.normalize(raw).config

    def mask(self, raw: str) -> str:
        return self.normalizer.mask(raw).config
