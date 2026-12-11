"""Telemetry writes the canonical schema: the metric's domain as the measurement, the rest of its name as the field,
its labels and `source` as tags, and the agent that collected it."""

import acex.inventory.inventory  # noqa: F401  — registers all SQLModel tables
from acex.models.asset import Asset, AssetCluster, AssetClusterLink
from acex.models.logical_node import LogicalNode
from acex.models.management_connections import ManagementConnection
from acex.models.node import AssetRefType, Node
from acex.observability.agents.manager import TelemetryAgentManager
from acex.observability.agents.models import TelemetryAgent, TelemetryAgentCapabilityLink, TelemetryAgentNodeLink
from acex.observability.components.base import NodeTarget
from acex.observability.components.snmp import SnmpTelemetry
from acex.observability.providers import NodeTargets, SnmpProvider
from acex.observability.registry import TelemetryRegistry
from acex.observability.renderers.telegraf import render_inputs, render_processors
from acex_devkit.metrics import BindingCatalog, MetricBindings, MetricSource, NodePlatform, SnmpBinding, SourceResolver
from acex_devkit.models.platform import OS, Vendor
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

FAN_TABLE = "1.3.6.1.4.1.9.9.13.1.4"
FANS = MetricBindings(
    snmp=[
        SnmpBinding(
            match={"vendor": "cisco"},
            table=FAN_TABLE,
            oid=f"{FAN_TABLE}.1.3",
            labels={"component": f"{FAN_TABLE}.1.2"},
            states={1: "ok", 2: "warning", 3: "critical", 4: "failed", 5: "not_present"},
        )
    ]
)


class Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session

    def add_node(
        self, hostname: str, ip: str, vendor: Vendor = Vendor.cisco, os: OS = OS.cisco_ios, version: str | None = None
    ) -> int:
        with Session(self.engine) as session:
            ln = LogicalNode(hostname=hostname, site="HQ")
            asset = Asset(
                vendor=vendor, os=os, os_version=version, hardware_model="WS-C2960X-48FPD-L", serial_number=hostname
            )
            session.add(ln)
            session.add(asset)
            session.flush()
            node = Node(asset_ref_id=asset.id, logical_node_id=ln.id)
            session.add(node)
            session.flush()
            session.add(ManagementConnection(node_id=node.id, target_ip=ip))
            session.commit()
            return node.id

    def add_agent(self, name: str, node_ids: list[int], capabilities: list[str]) -> int:
        with Session(self.engine) as session:
            agent = TelemetryAgent(name=name)
            session.add(agent)
            session.flush()
            session.add_all(TelemetryAgentNodeLink(telemetry_agent_id=agent.id, node_id=n) for n in node_ids)
            session.add_all(
                TelemetryAgentCapabilityLink(telemetry_agent_id=agent.id, capability=c) for c in capabilities
            )
            session.commit()
            return agent.id


def config_of(db: Db, agent_id: int) -> str:
    return TelemetryAgentManager(db, telemetry_registry=TelemetryRegistry(db)).get_config(agent_id, reveal_secrets=True)


def test_ping_writes_the_reachability_metrics_under_their_names_renamed_once_for_every_node():
    db = Db()
    nodes = [db.add_node("sw1", "192.0.2.1"), db.add_node("sw2", "192.0.2.2")]

    config = config_of(db, db.add_agent('probe "1"', nodes, ["icmp"]))

    assert '[global_tags]\n  telemetry_agent = "probe \\"1\\""' in config
    assert config.count('name_override = "reachability"') == 2
    assert config.count('source = "icmp"') == 2  # each node's tag
    assert 'source = ["icmp"]' in config  # the processor's
    assert config.count("[[processors.rename]]") == 1
    assert '    field = "average_response_ms"\n    dest = "latency"' in config
    assert 'fieldinclude = ["average_response_ms", "percent_packet_loss", "standard_deviation_ms"]' in config


def test_snmp_writes_uptime_in_seconds_to_the_system_measurement():
    db = Db()
    config = config_of(db, db.add_agent("a", [db.add_node("sw1", "192.0.2.1")], ["snmp"]))

    assert 'name = "system"' in config
    assert 'oid = "1.3.6.1.2.1.1.3.0"\n    name = "uptime"\n    conversion = "float(2)"' in config
    assert 'source = "snmp"' in config
    assert 'name = "source"' not in config  # sysName no longer overwrites the tag


def add_cluster_node(db: Db, hostname: str, models: list[str], versions: list[str] | None = None) -> int:
    """A node whose device is a cluster of assets, one of each model, on the versions given."""
    versions = versions or [None] * len(models)
    with Session(db.engine) as session:
        ln = LogicalNode(hostname=hostname, site="HQ")
        cluster = AssetCluster(name=hostname)
        members = [
            Asset(
                vendor=Vendor.cisco,
                os=OS.cisco_iosxe,
                os_version=version,
                hardware_model=model,
                serial_number=f"{hostname}-{i}",
            )
            for i, (model, version) in enumerate(zip(models, versions, strict=True))
        ]
        session.add_all([ln, cluster, *members])
        session.flush()
        session.add_all(
            [AssetClusterLink(asset_id=m.id, cluster_id=cluster.id, order=i) for i, m in enumerate(members)]
        )
        node = Node(asset_ref_type=AssetRefType.asset_cluster, asset_ref_id=cluster.id, logical_node_id=ln.id)
        session.add(node)
        session.flush()
        session.add(ManagementConnection(node_id=node.id, target_ip="192.0.2.9"))
        session.commit()
        return node.id


def test_a_cluster_is_the_platform_its_members_are():
    """A cluster has no vendor of its own: it is what its members agree on, and a model they differ in is unknown."""
    db = Db()
    stack = add_cluster_node(db, "stack1", ["C9300-48P", "C9300-48P"], ["17.9.4", "17.9.4"])
    mixed = add_cluster_node(db, "stack2", ["C9300-48P", "C9300-24T"], ["17.9.4", "17.6.5"])

    targets, _ = NodeTargets(db).load(None)
    platforms = {t.node_id: t.platform for t in targets}

    assert platforms[stack] == NodePlatform(
        vendor=Vendor.cisco, os=OS.cisco_iosxe, os_version="17.9.4", model="C9300-48P"
    )
    # A rule for versions holds for neither version of a cluster whose members differ: its OS's rule does.
    assert platforms[mixed] == NodePlatform(vendor=Vendor.cisco, os=OS.cisco_iosxe, os_version=None, model=None)


def test_a_node_with_no_binding_for_its_platform_is_reported():
    db = Db()
    node = db.add_node("sw1", "192.0.2.1")
    nothing = SourceResolver(BindingCatalog({}))

    result = SnmpProvider(nothing)(db, node_ids=[node])

    assert result.components == [] and [(s.node_id, s.reason) for s in result.skipped] == [(node, "no_binding")]


def test_a_table_is_walked_with_its_label_columns_as_tags_and_a_vendors_states_mapped_for_its_nodes():
    catalog = BindingCatalog({**dict(BindingCatalog()), "hardware.fan_status": FANS})
    plan = SourceResolver(catalog).plan(NodePlatform(vendor=Vendor.cisco), [MetricSource.snmp])[MetricSource.snmp]
    fans = [
        SnmpTelemetry(NodeTarget(node_id=n, hostname=f"sw{n}", target_ip="192.0.2.1"), "hardware", plan) for n in (1, 2)
    ]

    inputs, processors = render_inputs(fans[:1]), render_processors(fans)

    assert '  [[inputs.snmp.table]]\n    name = "hardware"' in inputs
    assert f'oid = "{FAN_TABLE}.1.2"\n    name = "component"\n    is_tag = true' in inputs
    assert processors.count("[[processors.enum]]") == 1
    # Telegraf passes a metric matching any key of a tagpass, so the node is its only key: a `source` beside it
    # would map every node's states with this vendor's mapping.
    assert '  [processors.enum.tagpass]\n    node_id = ["1", "2"]' in processors and "source" not in processors
    assert '      "2" = 3\n' in processors and '      "5" = 0\n' in processors  # warning, not_present


def test_a_nexus_keeps_the_power_supplies_of_its_entity_table_and_scales_its_memory_from_kilobytes():
    db = Db()
    nexus = db.add_node("nx1", "192.0.2.5", Vendor.cisco, OS.cisco_nxos, "10.2.5")

    config = config_of(db, db.add_agent("a", [nexus], ["snmp"]))

    assert "metricpass = \"(!('psu_status' in fields) || ('acex_where_1_0' in tags && " in config
    assert "tags['acex_where_1_0'] in ['6']))\"" in config
    assert 'tagexclude = ["acex_where_*"]' in config
    assert 'oid = "1.3.6.1.2.1.47.1.1.1.1.5"\n    name = "acex_where_1_0"\n    is_tag = true' in config
    assert '[[processors.scale]]\n  namepass = ["system"]' in config
    assert 'fields = ["memory_free", "memory_used"]\n    factor = 1024.0' in config
    assert 'name = "cpu_utilization"\n    conversion = "float"' in config  # a gauge is a float from any vendor


def test_a_fortigate_names_its_cpus_by_the_rows_index():
    db = Db()
    fortigate = db.add_node("fw1", "192.0.2.6", Vendor.fortinet, OS.fortinet_fortios, "7.4.1")

    config = config_of(db, db.add_agent("a", [fortigate], ["snmp"]))

    assert '  [[inputs.snmp.table]]\n    name = "system"\n    index_as_tag = true' in config
    assert '[[processors.rename]]\n  namepass = ["system"]\n  metricpass = "\'cpu_utilization\' in fields"' in config
    assert '    tag = "index"\n    dest = "cpu"' in config
    assert 'name = "hardware"' not in config  # nothing tells its fans from its other sensors
