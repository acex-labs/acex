"""A node can stand on an asset cluster, a stack of switches, which has no vendor or model of its own: telemetry and
the dashboards take its platform from the cluster's first member, and such a node no longer takes down the others."""

import acex.inventory.inventory  # noqa: F401  — registers all SQLModel tables
from acex.models.asset import Asset, AssetCluster, AssetClusterLink
from acex.models.logical_node import LogicalNode
from acex.models.management_connections import ManagementConnection
from acex.models.node import AssetRefType, Node
from acex.observability.agents.manager import TelemetryAgentManager
from acex.observability.agents.models import TelemetryAgent, TelemetryAgentCapabilityLink, TelemetryAgentNodeLink
from acex.observability.providers import NodeTargets
from acex.observability.registry import TelemetryRegistry
from acex.observability.renderers.grafana.renderer import GrafanaRenderer
from acex_devkit.metrics import NodePlatform
from acex_devkit.models.platform import OS, Vendor
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


class Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session

    def add_node(self, session: Session, hostname: str, ip: str, ref_type: AssetRefType, ref_id: int) -> int:
        ln = LogicalNode(hostname=hostname, site="HQ")
        session.add(ln)
        session.flush()
        node = Node(asset_ref_type=ref_type, asset_ref_id=ref_id, logical_node_id=ln.id)
        session.add(node)
        session.flush()
        session.add(ManagementConnection(node_id=node.id, target_ip=ip))
        return node.id

    def add_asset(self, session: Session, serial: str, model: str) -> Asset:
        asset = Asset(vendor=Vendor.cisco, os=OS.cisco_ios, hardware_model=model, serial_number=serial)
        session.add(asset)
        session.flush()
        return asset

    def add_stack(self) -> tuple[int, int]:
        """A plain switch and a stack of two whose member listed first is a C9300; the node ids."""
        with Session(self.engine) as session:
            single = self.add_asset(session, "S1", "WS-C2960X-48FPD-L")
            second = self.add_asset(session, "S3", "C9300-24T")
            first = self.add_asset(session, "S2", "C9300-48P")
            stack = AssetCluster(name="core-stack")
            session.add(stack)
            session.flush()
            session.add(AssetClusterLink(asset_id=second.id, cluster_id=stack.id, order=1))
            session.add(AssetClusterLink(asset_id=first.id, cluster_id=stack.id, order=0))
            switch = self.add_node(session, "sw1", "192.0.2.1", AssetRefType.asset, single.id)
            core = self.add_node(session, "core", "192.0.2.2", AssetRefType.asset_cluster, stack.id)
            session.commit()
            return switch, core

    def add_agent(self, node_ids: list[int], capabilities: list[str]) -> int:
        with Session(self.engine) as session:
            agent = TelemetryAgent(name="probe")
            session.add(agent)
            session.flush()
            session.add_all(TelemetryAgentNodeLink(telemetry_agent_id=agent.id, node_id=n) for n in node_ids)
            session.add_all(
                TelemetryAgentCapabilityLink(telemetry_agent_id=agent.id, capability=c) for c in capabilities
            )
            session.commit()
            return agent.id


def test_a_cluster_node_is_the_platform_of_the_clusters_first_member():
    db = Db()
    switch, core = db.add_stack()

    targets, _ = NodeTargets(db).load()

    platforms = {t.node_id: t.platform for t in targets}
    assert platforms[core] == NodePlatform(vendor=Vendor.cisco, os=OS.cisco_ios, model="C9300-48P")
    assert platforms[switch].model == "WS-C2960X-48FPD-L"


def test_an_agent_with_a_cluster_node_gets_a_config_for_all_of_its_nodes():
    db = Db()
    nodes = db.add_stack()

    config = TelemetryAgentManager(db, telemetry_registry=TelemetryRegistry(db)).get_config(
        db.add_agent(list(nodes), ["icmp"]), reveal_secrets=True
    )

    assert "192.0.2.1" in config and "192.0.2.2" in config


def test_the_dashboards_are_offered_with_a_cluster_node():
    db = Db()
    db.add_agent(list(db.add_stack()), ["icmp"])

    offered = {d["uid"] for d in GrafanaRenderer(TelemetryRegistry(db)).list_dashboards()}

    assert "acex-global" in offered
