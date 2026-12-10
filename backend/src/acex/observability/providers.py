from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from acex.models.asset import Asset, AssetClusterLink
from acex.models.logical_node import LogicalNode
from acex.models.management_connections import ManagementConnection
from acex.models.node import AssetRefType, Node
from acex.observability.components.base import NodeTarget, TelemetryComponent
from acex.observability.components.icmp_ping import IcmpPingTelemetry
from acex.observability.components.snmp import SnmpTelemetry
from acex.placements import NOWHERE, Placements
from acex_devkit.metrics import MetricSource, NodePlatform, SourceResolver
from sqlmodel import select

# Stable reason codes for nodes a provider could not render.
NODE_NOT_FOUND = "node_not_found"
NO_LOGICAL_NODE = "no_logical_node"
NO_MANAGEMENT_IP = "no_management_ip"
COMPONENT_ERROR = "component_error"
#: No metric has a binding for the node's platform from the provider's source.
NO_BINDING = "no_binding"


@dataclass(frozen=True)
class SkippedNode:
    node_id: int
    reason: str
    detail: str | None = None


@dataclass
class ProviderResult:
    components: list[TelemetryComponent] = field(default_factory=list)
    skipped: list[SkippedNode] = field(default_factory=list)


# A provider takes the db manager plus optional keyword args
# (`node_ids`, `credential_manager`) and returns either a ProviderResult
# or — for legacy providers — a bare list of components.
Provider = Callable[..., ProviderResult | list[TelemetryComponent]]


class NodeTargets:
    """The nodes telemetry collects, each with its management IP, its platform and where it stands."""

    def __init__(self, db_manager):
        self.db = db_manager

    def load(self, node_ids: Iterable[int] | None = None) -> tuple[list[NodeTarget], list[SkippedNode]]:
        """The nodes that can be collected, and those that cannot. `node_ids=None` means every node (used for global
        views such as Grafana dashboards)."""
        targets: list[NodeTarget] = []
        skipped: list[SkippedNode] = []
        requested = set(node_ids) if node_ids is not None else None
        if requested is not None and not requested:
            return targets, skipped

        session = next(self.db.get_session())
        try:
            statement = select(Node)
            if requested is not None:
                statement = statement.where(Node.id.in_(requested))
            nodes = session.exec(statement).all()
            ln_ids = [n.logical_node_id for n in nodes]
            logical = (
                {ln.id: ln for ln in session.exec(select(LogicalNode).where(LogicalNode.id.in_(ln_ids))).all()}
                if ln_ids
                else {}
            )
            ips = self._management_ips(session, [n.id for n in nodes])
            platforms = self._platforms(session, nodes)
        finally:
            session.close()

        placements = Placements(self.db).of(ln.site for ln in logical.values() if ln.site)
        if requested is not None:
            skipped += [SkippedNode(missing, NODE_NOT_FOUND) for missing in sorted(requested - {n.id for n in nodes})]
        for node in nodes:
            ln = logical.get(node.logical_node_id)
            if not ln:
                skipped.append(SkippedNode(node.id, NO_LOGICAL_NODE))
            elif not ips.get(node.id):
                skipped.append(SkippedNode(node.id, NO_MANAGEMENT_IP))
            else:
                placement = placements.get(ln.site, NOWHERE)
                targets.append(
                    NodeTarget(
                        node_id=node.id,
                        hostname=ln.hostname,
                        target_ip=ips[node.id],
                        site=ln.site,
                        region=placement.region,
                        availability_zone=placement.availability_zone,
                        role=ln.role,
                        platform=platforms.get(node.id, NodePlatform()),
                    )
                )
        return targets, skipped

    @staticmethod
    def _management_ips(session, node_ids: list[int]) -> dict[int, str]:
        """The primary connection's IP of each node, otherwise any."""
        connections = (
            session.exec(select(ManagementConnection).where(ManagementConnection.node_id.in_(node_ids))).all()
            if node_ids
            else []
        )
        ips: dict[int, str] = {}
        for c in connections:
            if c.target_ip and (c.node_id not in ips or c.primary):
                ips[c.node_id] = c.target_ip
        return ips

    @staticmethod
    def _platforms(session, nodes: list[Node]) -> dict[int, NodePlatform]:
        """What each node is, read from its asset or its cluster."""
        refs = {kind: [n.asset_ref_id for n in nodes if n.asset_ref_type == kind] for kind in AssetRefType}
        assets = {a.id: a for a in session.exec(select(Asset).where(Asset.id.in_(refs[AssetRefType.asset]))).all()}
        # A cluster has no vendor or model of its own: it is what its first member is.
        clusters: dict[int, Asset] = {}
        links = (
            select(AssetClusterLink.cluster_id, Asset)
            .join(Asset, Asset.id == AssetClusterLink.asset_id)
            .where(AssetClusterLink.cluster_id.in_(refs[AssetRefType.asset_cluster]))
            .order_by(AssetClusterLink.cluster_id, AssetClusterLink.order, Asset.id)
        )
        for cluster_id, member in session.exec(links).all():
            clusters.setdefault(cluster_id, member)
        platforms: dict[int, NodePlatform] = {}
        for node in nodes:
            owner = (assets if node.asset_ref_type == AssetRefType.asset else clusters).get(node.asset_ref_id)
            if owner is not None:
                platforms[node.id] = NodePlatform(vendor=owner.vendor, os=owner.os, model=owner.hardware_model)
        return platforms


class NodeComponentProvider:
    """Builds the components of one source for each node, from the bindings the resolver picks for its platform.

    Called as a provider: `provider(db_manager, node_ids=..., credential_manager=...)`. Nodes that cannot be
    rendered are reported in `ProviderResult.skipped`, and one broken node does not stop the others.
    """

    source: MetricSource

    def __init__(self, resolver: SourceResolver | None = None):
        self.resolver = resolver or SourceResolver()

    def __call__(self, db_manager, node_ids: Iterable[int] | None = None, credential_manager=None) -> ProviderResult:
        targets, skipped = NodeTargets(db_manager).load(node_ids)
        result = ProviderResult(skipped=skipped)
        for target in targets:
            bindings = self.resolver.plan(target.platform, [self.source]).get(self.source, {})
            if not bindings:
                result.skipped.append(SkippedNode(target.node_id, NO_BINDING))
                continue
            try:
                result.components += self.components(target, bindings, credential_manager)
            except Exception as e:
                # One broken node (e.g. an undecryptable credential) must not take down rendering for every other.
                detail = str(getattr(e, "detail", None) or e) or type(e).__name__
                result.skipped.append(SkippedNode(target.node_id, COMPONENT_ERROR, detail))
        return result

    def components(self, target: NodeTarget, bindings: dict, credential_manager) -> list[TelemetryComponent]:
        raise NotImplementedError


class IcmpPingProvider(NodeComponentProvider):
    source = MetricSource.icmp

    def components(self, target: NodeTarget, bindings: dict, credential_manager) -> list[TelemetryComponent]:
        return [IcmpPingTelemetry(target, bindings)]


class SnmpProvider(NodeComponentProvider):
    """One component per node and domain, polled with the node's community, else its site's, else `public`."""

    source = MetricSource.snmp

    def components(self, target: NodeTarget, bindings: dict, credential_manager) -> list[TelemetryComponent]:
        community = self.community(target, credential_manager)
        domains = sorted({metric.split(".")[0] for metric in bindings})
        return [SnmpTelemetry(target, domain, bindings, community) for domain in domains]

    @staticmethod
    def community(target: NodeTarget, credential_manager) -> str:
        if credential_manager is None:
            return "public"
        node_community = credential_manager.get_node_community(target.node_id)
        if node_community is not None:
            return node_community
        return credential_manager.get_site_community(target.site) if target.site is not None else "public"


icmp_ping_provider = IcmpPingProvider()
snmp_provider = SnmpProvider()
