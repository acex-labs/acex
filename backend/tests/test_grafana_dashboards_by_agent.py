"""The generated dashboards follow what the telemetry agents measure: one appears when some agent is granted its
capability and there are nodes it collects their metrics for, and not before, so that nobody opens a board of panels
that say "No data"."""

import acex.inventory.inventory  # noqa: F401  — registers all SQLModel tables
import pytest
from acex.api import auth
from acex.models.logical_node import LogicalNode
from acex.models.management_connections import ManagementConnection
from acex.models.node import Node
from acex.observability.agents.models import TelemetryAgent, TelemetryAgentCapabilityLink
from acex.observability.capability import TelemetryCapability
from acex.observability.registry import TelemetryRegistry
from acex.observability.renderers.grafana.renderer import GrafanaRenderer
from acex.settings.influxdb import InfluxDBSettings
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

LEVELS_WITHOUT_PLACES = {"acex-global", "acex-site", "acex-node", "acex-changes-compliance", "acex-collection"}


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


@pytest.fixture
def db():
    return _Db()


@pytest.fixture
def renderer(db):
    return GrafanaRenderer(TelemetryRegistry(db), InfluxDBSettings(url="http://influx:8181", database="acex"))


def _add_node(db, hostname: str = "got-sw-1", ip: str = "192.0.2.1") -> int:
    with Session(db.engine) as s:
        logical = LogicalNode(hostname=hostname, site="got")
        s.add(logical)
        s.flush()
        node = Node(asset_ref_id=logical.id, logical_node_id=logical.id)
        s.add(node)
        s.flush()
        s.add(ManagementConnection(node_id=node.id, target_ip=ip))
        s.commit()
        return node.id


def _add_agent(db, *capabilities: str, name: str = "agent") -> int:
    with Session(db.engine) as s:
        agent = TelemetryAgent(name=name)
        s.add(agent)
        s.flush()
        for capability in capabilities:
            s.add(TelemetryAgentCapabilityLink(telemetry_agent_id=agent.id, capability=capability))
        s.commit()
        return agent.id


def _offered(renderer) -> set[str]:
    return {d["uid"] for d in renderer.list_dashboards()}


def _titles(renderer, uid: str) -> set[str]:
    return {p["title"] for p in renderer.get_dashboard(uid)["panels"]}


def test_no_agent_means_no_dashboard_even_with_nodes(db, renderer):
    _add_node(db)

    assert renderer.registry.granted_capabilities() == set()
    assert _offered(renderer) == set()
    with pytest.raises(HTTPException) as refused:
        renderer.get_dashboard("acex-global")
    assert refused.value.status_code == 404


def test_an_agent_with_only_snmp_gives_the_levels_of_what_snmp_collects(db, renderer):
    """The stage lab: its agent measures SNMP, and its devices cannot be pinged."""
    _add_node(db)
    _add_agent(db, "snmp")

    assert renderer.registry.granted_capabilities() == {TelemetryCapability.snmp}
    # SNMP reads the interfaces of any vendor; no region is modelled, so that level is not offered.
    assert _offered(renderer) == LEVELS_WITHOUT_PLACES | {"acex-interface"}
    node = _titles(renderer, "acex-node")
    assert {"Uptime", "Interfaces"} <= node and "Latency per probe" not in node


def test_pinging_alone_gives_no_interfaces(db, renderer):
    _add_node(db)
    _add_agent(db, "icmp")

    assert _offered(renderer) == LEVELS_WITHOUT_PLACES
    with pytest.raises(HTTPException) as refused:
        renderer.get_dashboard("acex-interface")
    assert refused.value.status_code == 404


def test_the_panels_of_ping_appear_when_an_agent_is_granted_icmp(db, renderer):
    _add_node(db)
    agent_id = _add_agent(db, "snmp")
    assert "Nodes down" not in _titles(renderer, "acex-global")

    with Session(db.engine) as s:
        s.add(TelemetryAgentCapabilityLink(telemetry_agent_id=agent_id, capability="icmp"))
        s.commit()

    assert "Nodes down" in _titles(renderer, "acex-global")
    assert "Latency per probe" in _titles(renderer, "acex-node")


def test_it_is_enough_that_one_of_several_agents_has_the_capability(db, renderer):
    _add_node(db)
    _add_agent(db, "snmp", name="a")
    _add_agent(db, "snmp", "icmp", name="b")
    _add_agent(db, "syslog_rfc5424", name="c")

    assert renderer.registry.granted_capabilities() == {
        TelemetryCapability.snmp,
        TelemetryCapability.icmp,
        TelemetryCapability.syslog_rfc5424,
    }
    assert _offered(renderer) == LEVELS_WITHOUT_PLACES | {"acex-interface"}


def test_a_granted_capability_without_nodes_has_nothing_to_show_yet(db, renderer):
    _add_agent(db, "icmp", "snmp")

    assert _offered(renderer) == set()


def test_the_capability_of_an_agent_that_is_deleted_stops_counting(db, renderer):
    _add_node(db)
    agent_id = _add_agent(db, "icmp")
    assert _offered(renderer) == LEVELS_WITHOUT_PLACES

    with Session(db.engine) as s:
        s.delete(s.get(TelemetryAgentCapabilityLink, (agent_id, "icmp")))
        s.delete(s.get(TelemetryAgent, agent_id))
        s.commit()

    assert _offered(renderer) == set()


def test_the_api_lists_what_grafana_sync_should_put_in_grafana(db, renderer):
    """grafana-sync reads this list, fetches each dashboard and removes the others from its folder."""
    from types import SimpleNamespace

    from acex.api.routers import observability
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    app.dependency_overrides[auth.get_current_user] = lambda: {}  # the routes' permissions are tested elsewhere
    engine = SimpleNamespace(inventory=SimpleNamespace(grafana_renderer=renderer), influxdb_settings=None)
    app.include_router(observability.create_router(engine))
    client = TestClient(app)
    listing = "/api/v1/observability/grafana/dashboards"
    _add_node(db)

    assert client.get(listing).json() == []
    _add_agent(db, "icmp")
    assert {d["uid"] for d in client.get(listing).json()} == LEVELS_WITHOUT_PLACES
    assert client.get(f"{listing}/acex-global").status_code == 200
    assert client.get(f"{listing}/acex-interface").status_code == 404
