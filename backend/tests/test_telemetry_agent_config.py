"""Telemetry agent config flow: node scoping, per-capability coverage,
per-node error isolation, and last_config_poll semantics."""

import acex.inventory.inventory  # noqa: F401  — registers all SQLModel tables
import pytest
from acex.models.logical_node import LogicalNode
from acex.models.management_connections import ManagementConnection
from acex.models.node import Node
from acex.observability.agents.manager import TelemetryAgentManager
from acex.observability.agents.models import (
    TelemetryAgent,
    TelemetryAgentCapabilityLink,
    TelemetryAgentNodeLink,
)
from acex.observability.components.base import NodeTarget
from acex.observability.components.icmp_ping import IcmpPingTelemetry
from acex.observability.registry import TelemetryRegistry
from acex_devkit.models.node_response import NodeAdminStatus
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


class _Db:
    def __init__(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _CredentialManager:
    """Stub: raises for nodes in `broken`, records every lookup."""

    def __init__(self, broken: set[int] = frozenset()):
        self.broken = broken
        self.lookups: list[int] = []

    def get_node_community(self, node_id: int):
        self.lookups.append(node_id)
        if node_id in self.broken:
            raise HTTPException(status_code=503, detail="Vault unreachable")
        return None

    def get_site_community(self, site_name: str) -> str:
        return "public"


@pytest.fixture
def db():
    return _Db()


def _add_node(db, *, hostname: str, ip: str | None = "10.0.0.1", with_ln: bool = True) -> int:
    with Session(db.engine) as s:
        ln_id = 9999
        if with_ln:
            ln = LogicalNode(hostname=hostname, site="sto1")
            s.add(ln)
            s.flush()
            ln_id = ln.id
        # No asset row is needed, but an asset backs one node instance only, so each node gets its own.
        node = Node(asset_ref_id=ln_id, logical_node_id=ln_id)
        s.add(node)
        s.flush()
        if ip is not None:
            s.add(ManagementConnection(node_id=node.id, target_ip=ip))
        s.commit()
        return node.id


def _add_agent(db, *, node_ids: list[int], capabilities: list[str]) -> int:
    with Session(db.engine) as s:
        agent = TelemetryAgent(name="agent")
        s.add(agent)
        s.flush()
        for nid in node_ids:
            s.add(TelemetryAgentNodeLink(telemetry_agent_id=agent.id, node_id=nid))
        for cap in capabilities:
            s.add(TelemetryAgentCapabilityLink(telemetry_agent_id=agent.id, capability=cap))
        s.commit()
        return agent.id


def _last_poll(db, agent_id: int) -> str | None:
    with Session(db.engine) as s:
        return s.get(TelemetryAgent, agent_id).last_config_poll


def _manager(db, credential_manager=None) -> TelemetryAgentManager:
    return TelemetryAgentManager(db, telemetry_registry=TelemetryRegistry(db, credential_manager))


def _coverage(resp) -> dict[int, dict[str, tuple]]:
    """node_id -> {capability: (status, reason)} for compact assertions."""
    return {
        n.node_id: {str(cap): (c.status, c.reason) for cap, c in n.capabilities.items()} for n in resp.node_coverage
    }


def test_node_without_ip_is_reported_not_silently_dropped(db):
    ok = _add_node(db, hostname="r1", ip="10.0.0.1")
    no_ip = _add_node(db, hostname="r2", ip=None)
    agent_id = _add_agent(db, node_ids=[ok, no_ip], capabilities=["icmp", "snmp"])
    tam = _manager(db, _CredentialManager())

    config = tam.get_config(agent_id, reveal_secrets=True)
    assert 'node = "r1"' in config
    assert 'node = "r2"' not in config

    resp = tam.get(agent_id, include_coverage=True)
    assert [n.node_id for n in resp.node_coverage] == resp.resolved_nodes == sorted([ok, no_ip])
    assert {n.node_id: n.hostname for n in resp.node_coverage} == {ok: "r1", no_ip: "r2"}
    assert _coverage(resp) == {
        ok: {"icmp": ("rendered", None), "snmp": ("rendered", None)},
        no_ip: {"icmp": ("skipped", "no_management_ip"), "snmp": ("skipped", "no_management_ip")},
    }


def test_node_without_logical_node_is_reported(db):
    orphan = _add_node(db, hostname="x", with_ln=False)
    agent_id = _add_agent(db, node_ids=[orphan], capabilities=["icmp"])

    [n] = _manager(db).get(agent_id, include_coverage=True).node_coverage
    assert n.hostname is None
    assert n.capabilities["icmp"].reason == "no_logical_node"


def test_broken_credential_gives_partial_coverage(db):
    """ICMP still renders for a node whose SNMP credential is broken."""
    good = _add_node(db, hostname="good", ip="10.0.0.1")
    bad = _add_node(db, hostname="bad", ip="10.0.0.2")
    agent_id = _add_agent(db, node_ids=[good, bad], capabilities=["icmp", "snmp"])
    tam = _manager(db, _CredentialManager(broken={bad}))

    config = tam.get_config(agent_id, reveal_secrets=True)
    assert 'agents = ["udp://10.0.0.1:161"]' in config
    assert 'agents = ["udp://10.0.0.2:161"]' not in config
    assert 'urls = ["10.0.0.2"]' in config  # ping still rendered

    resp = tam.get(agent_id, include_coverage=True)
    assert _coverage(resp)[bad] == {"icmp": ("rendered", None), "snmp": ("skipped", "component_error")}
    [bad_cov] = [n for n in resp.node_coverage if n.node_id == bad]
    assert bad_cov.capabilities["snmp"].detail == "Vault unreachable"


def test_coverage_source_and_agent_level_capabilities(db):
    from acex_devkit.models.telemetry_agent import TelemetryAgentMatchRuleCreate

    explicit_only = _add_node(db, hostname="got-r1")
    both = _add_node(db, hostname="sto-r1")
    rule_only = _add_node(db, hostname="sto-r2")
    agent_id = _add_agent(db, node_ids=[explicit_only, both], capabilities=["icmp", "snmp_trap", "syslog_rfc5424"])
    with Session(db.engine) as s:
        s.get(LogicalNode, s.get(Node, explicit_only).logical_node_id).site = "got1"
        s.commit()
    tam = _manager(db)
    tam.add_rule(agent_id, TelemetryAgentMatchRuleCreate(site="sto"))

    resp = tam.get(agent_id, include_coverage=True)
    assert {n.node_id: n.source for n in resp.node_coverage} == {
        explicit_only: "explicit",
        both: "both",
        rule_only: "rule",
    }
    # Agent-level listeners are not per node.
    assert all(set(n.capabilities) == {"icmp"} for n in resp.node_coverage)


def test_ungranted_capability_provider_is_not_invoked(db):
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp"])
    creds = _CredentialManager()

    config = _manager(db, creds).get_config(agent_id)
    assert "[[inputs.ping]]" in config
    assert "[[inputs.snmp]]" not in config
    assert creds.lookups == []


def test_only_agent_nodes_are_rendered(db):
    mine = _add_node(db, hostname="mine", ip="10.0.0.1")
    _add_node(db, hostname="other", ip="10.0.0.2")
    agent_id = _add_agent(db, node_ids=[mine], capabilities=["icmp"])

    config = _manager(db).get_config(agent_id)
    assert 'node = "mine"' in config
    assert 'node = "other"' not in config


def test_last_config_poll_set_only_after_successful_render(db):
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp", "snmp_trap"])
    tam = _manager(db)

    # Agent-level trap credential with no credential manager → render fails.
    with Session(db.engine) as s:
        s.get(TelemetryAgent, agent_id).snmpv2c_credential_id = 1
        s.commit()
    with pytest.raises(HTTPException) as exc:
        tam.get_config(agent_id)
    assert exc.value.status_code == 400
    assert _last_poll(db, agent_id) is None

    with Session(db.engine) as s:
        s.get(TelemetryAgent, agent_id).snmpv2c_credential_id = None
        s.commit()
    tam.get_config(agent_id)
    assert _last_poll(db, agent_id) is not None


def test_coverage_is_opt_in(db):
    """Listings and plain gets (what telemetry agents poll) skip the providers, but for the first poll of an agent
    a process answers, which compares the config it renders with the one the agent was given."""
    nid = _add_node(db, hostname="r2", ip="10.0.0.1")  # renderable → SNMP would look up credentials
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp", "snmp"])
    creds = _CredentialManager()
    tam = _manager(db, creds)

    [listed] = tam.query()
    assert listed.node_coverage == []
    tam.get(agent_id)
    creds.lookups.clear()
    plain = tam.get(agent_id)
    assert plain.node_coverage == []
    assert plain.resolved_nodes == [nid]
    assert creds.lookups == []  # no provider ran

    assert [n.node_id for n in tam.get(agent_id, include_coverage=True).node_coverage] == [nid]
    assert creds.lookups == [nid]  # opting in does run them


def _revision(db, agent_id: int) -> int:
    with Session(db.engine) as s:
        return s.get(TelemetryAgent, agent_id).config_revision


def _acked(db, agent_id: int) -> None:
    """The agent acked its latest revision, as it does after each poll."""
    with Session(db.engine) as s:
        agent = s.get(TelemetryAgent, agent_id)
        agent.acked_revision = agent.config_revision
        s.commit()


def _given_by_an_older_backend(db, agent_id: int) -> None:
    """The agent was given a config this backend no longer renders, e.g. before new bindings were shipped."""
    with Session(db.engine) as s:
        s.get(TelemetryAgent, agent_id).config_digest = "0" * 64
        s.commit()


def test_a_running_agent_gets_what_a_new_backend_renders(db):
    """An agent fetches its config only when its revision changes, and a new backend version changes what is
    rendered without anyone editing the agent: the first poll a process answers bumps the revision, once."""
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp"])
    _given_by_an_older_backend(db, agent_id)
    _acked(db, agent_id)
    before = _revision(db, agent_id)

    assert _manager(db).get(agent_id).config_revision == before + 1
    assert _manager(db).get(agent_id).config_revision == before + 1  # another backend, the same render: no bump


def test_an_agent_given_what_is_rendered_is_not_bumped(db):
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp"])
    _manager(db).get_config(agent_id, reveal_secrets=True)  # the agent fetched what this backend renders
    _acked(db, agent_id)
    before = _revision(db, agent_id)

    assert _manager(db).get(agent_id).config_revision == before


def test_an_agent_with_a_change_it_has_not_fetched_is_not_bumped_again(db):
    """Its nodes changed, so its revision was bumped and it fetches its config anyway: no second bump."""
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp"])
    _given_by_an_older_backend(db, agent_id)
    _acked(db, agent_id)
    with Session(db.engine) as s:
        s.get(TelemetryAgent, agent_id).config_revision += 1  # bumped for a change of its nodes, not yet acked
        s.commit()
    before = _revision(db, agent_id)

    assert _manager(db).get(agent_id).config_revision == before


def test_a_person_viewing_the_config_does_not_count_as_giving_it(db):
    """Otherwise a look at the config after a rollout would stop the agent from ever getting it."""
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp"])
    _given_by_an_older_backend(db, agent_id)
    _acked(db, agent_id)
    _manager(db).get_config(agent_id)  # masked: the frontend's "View config"
    before = _revision(db, agent_id)

    assert _manager(db).get(agent_id).config_revision == before + 1


def test_a_config_that_cannot_be_rendered_bumps_nothing_and_the_poll_still_answers(db):
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp", "snmp_trap"])
    with Session(db.engine) as s:
        s.get(TelemetryAgent, agent_id).snmpv2c_credential_id = 1  # no credential manager: rendering fails
        s.commit()
    before = _revision(db, agent_id)

    assert _manager(db).get(agent_id).config_revision == before


def test_build_still_covers_all_nodes_for_global_views(db):
    a = _add_node(db, hostname="a", ip="10.0.0.1")
    b = _add_node(db, hostname="b", ip="10.0.0.2")

    pings = TelemetryRegistry(db).by_kind(IcmpPingTelemetry.kind)
    assert {p.node_id for p in pings} == {a, b}


def test_crud_paths_resolve_nodes_and_links(db):
    """Covers the select()/delete() paths: rules, links, capability swap, cascade delete."""
    from acex_devkit.models.telemetry_agent import TelemetryAgentMatchRuleCreate, TelemetryAgentUpdate

    sto = _add_node(db, hostname="sto-r1")
    agent_id = _add_agent(db, node_ids=[], capabilities=["icmp"])
    tam = _manager(db)

    rule = tam.add_rule(agent_id, TelemetryAgentMatchRuleCreate(site="sto"))
    assert tam.get(agent_id).resolved_nodes == [sto]
    tam.remove_rule(agent_id, rule.id)
    assert tam.get(agent_id).resolved_nodes == []

    tam.add_node(agent_id, sto)
    with pytest.raises(HTTPException) as exc:
        tam.add_node(agent_id, sto)
    assert exc.value.status_code == 409
    assert tam.query(node_id=sto)[0].id == agent_id
    tam.bump_revisions_for_node(sto)
    assert tam.get(agent_id).config_revision >= 1
    tam.remove_node(agent_id, sto)

    updated = tam.update(agent_id, TelemetryAgentUpdate(capabilities=["snmp"]))
    assert updated.capabilities == ["snmp"]
    assert [a.id for a in tam.query(capability="snmp")] == [agent_id]

    tam.delete(agent_id)
    assert tam.query() == []


def test_legacy_list_provider_is_scoped_by_target_node(db):
    mine = _add_node(db, hostname="mine")
    agent_id = _add_agent(db, node_ids=[mine], capabilities=["icmp"])

    registry = TelemetryRegistry(db)

    def legacy(db_manager):
        return [
            IcmpPingTelemetry(NodeTarget(node_id=mine, hostname="legacy-mine", target_ip="192.0.2.1"), {}),
            IcmpPingTelemetry(NodeTarget(node_id=mine + 100, hostname="legacy-other", target_ip="192.0.2.2"), {}),
        ]

    registry.register_provider(legacy)
    config = TelemetryAgentManager(db, telemetry_registry=registry).get_config(agent_id)
    assert 'node = "legacy-mine"' in config
    assert 'node = "legacy-other"' not in config


# --- Telegraf input fallback ---


@pytest.mark.parametrize(
    "node_kwargs, capabilities, expect_internal",
    [
        (None, ["icmp", "snmp"], True),  # agent with no nodes yet
        ({"ip": None}, ["icmp", "snmp"], True),  # all nodes skipped
        ({"ip": "10.0.0.1"}, ["icmp"], False),  # node input rendered
        (None, ["snmp_trap"], False),  # trap listener is an input
        (None, ["syslog_rfc5424"], False),  # syslog listener is an input
        (None, [], True),  # no capabilities at all
    ],
)
def test_internal_input_fallback_when_config_has_no_inputs(db, node_kwargs, capabilities, expect_internal):
    node_ids = [_add_node(db, hostname="r1", **node_kwargs)] if node_kwargs is not None else []
    agent_id = _add_agent(db, node_ids=node_ids, capabilities=capabilities)

    config = _manager(db).get_config(agent_id)
    assert ("[[inputs.internal]]" in config) is expect_internal
    assert "[[inputs." in config  # Telegraf never gets an input-less config


# --- config_revision bumps on node attribute changes ---


def _revision(db, agent_id: int) -> int:
    with Session(db.engine) as s:
        return s.get(TelemetryAgent, agent_id).config_revision


def _services(db):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from acex.inventory.logical_node_service import LogicalNodeService
    from acex.inventory.node_service import NodeService
    from acex.plugins.adaptors.logical_node_adapter import LogicalNodeAdapter
    from acex.plugins.adaptors.node_adapter import NodeAdapter
    from acex.plugins.integrations.database import DatabasePlugin

    tam = _manager(db)
    ln_service = LogicalNodeService(
        LogicalNodeAdapter(DatabasePlugin(db, LogicalNode)),
        config_compiler=None,
        integrations=None,
        db_manager=db,
        telemetry_agent_manager=tam,
    )
    node_service = NodeService(NodeAdapter(DatabasePlugin(db, Node)), SimpleNamespace(telemetry_agent_manager=tam))
    # update() answers with get(), which reads assets and logical nodes this inventory does not have.
    node_service.get = AsyncMock(return_value=None)
    return tam, ln_service, node_service, asyncio.run


def test_site_change_bumps_agents_gaining_and_losing_the_node(db):
    from acex_devkit.models.telemetry_agent import TelemetryAgentMatchRuleCreate

    nid = _add_node(db, hostname="r1")  # site "sto1"
    tam, ln_service, _, run = _services(db)
    sto = _add_agent(db, node_ids=[], capabilities=["icmp"])
    got = _add_agent(db, node_ids=[], capabilities=["icmp"])
    unrelated = _add_agent(db, node_ids=[], capabilities=["icmp"])
    tam.add_rule(sto, TelemetryAgentMatchRuleCreate(site="sto"))
    tam.add_rule(got, TelemetryAgentMatchRuleCreate(site="got"))
    tam.add_rule(unrelated, TelemetryAgentMatchRuleCreate(site="mal"))
    before = {a: _revision(db, a) for a in (sto, got, unrelated)}

    with Session(db.engine) as s:
        ln_id = s.get(Node, nid).logical_node_id
    run(ln_service.update(str(ln_id), LogicalNode(site="got1")))

    assert _revision(db, sto) == before[sto] + 1  # lost the node
    assert _revision(db, got) == before[got] + 1  # gained the node
    assert _revision(db, unrelated) == before[unrelated]
    with Session(db.engine) as s:
        ln = s.get(LogicalNode, ln_id)
        assert (ln.site, ln.hostname) == ("got1", "r1")  # partial update kept hostname
    assert tam.get(got).resolved_nodes == [nid]


def test_role_change_bumps_explicitly_linked_agent(db):
    nid = _add_node(db, hostname="r1")
    tam, ln_service, _, run = _services(db)
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp"])
    before = _revision(db, agent_id)

    with Session(db.engine) as s:
        ln_id = s.get(Node, nid).logical_node_id
    run(ln_service.update(str(ln_id), LogicalNode(role="access")))

    assert _revision(db, agent_id) == before + 1


def test_node_status_change_bumps_status_rule_agent(db):
    from acex_devkit.models.telemetry_agent import TelemetryAgentMatchRuleCreate

    nid = _add_node(db, hostname="r1")  # admin_status "planned"
    tam, _, node_service, run = _services(db)
    agent_id = _add_agent(db, node_ids=[], capabilities=["icmp"])
    tam.add_rule(agent_id, TelemetryAgentMatchRuleCreate(admin_status="active"))
    before = _revision(db, agent_id)

    run(node_service.update(str(nid), Node(admin_status=NodeAdminStatus.active)))

    assert _revision(db, agent_id) == before + 1
    assert tam.get(agent_id).resolved_nodes == [nid]


def test_failed_update_does_not_bump(db):
    nid = _add_node(db, hostname="r1")
    tam, ln_service, _, run = _services(db)
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["icmp"])
    before = _revision(db, agent_id)

    def boom(*_):
        raise RuntimeError("plugin down")

    ln_service.adapter.update = boom
    with Session(db.engine) as s:
        ln_id = s.get(Node, nid).logical_node_id
    with pytest.raises(RuntimeError):
        run(ln_service.update(str(ln_id), LogicalNode(site="got1")))

    assert _revision(db, agent_id) == before


# --- declarative explicit-node membership (PUT …/nodes) ---


def _collection_manager_and_agent(db):
    from acex.inventory.collection_agent_manager import CollectionAgentManager
    from acex.models.collection_agent import CollectionAgent

    with Session(db.engine) as s:
        agent = CollectionAgent(name="collector")
        s.add(agent)
        s.commit()
        agent_id = agent.id
    return CollectionAgentManager(db), agent_id, CollectionAgent


def _agent_revision(db, model, agent_id: int) -> int:
    with Session(db.engine) as s:
        return s.get(model, agent_id).config_revision


def _flavours(db):
    """(manager, agent_id, agent_model) for both telemetry and collection agents."""
    tam = _manager(db)
    t_id = _add_agent(db, node_ids=[], capabilities=["icmp"])
    cam, c_id, c_model = _collection_manager_and_agent(db)
    return [(tam, t_id, TelemetryAgent), (cam, c_id, c_model)]


@pytest.mark.parametrize("flavour", [0, 1], ids=["telemetry", "collection"])
def test_set_nodes_replaces_membership_and_bumps_once(db, flavour):
    from acex_devkit.models.agent_manifest import AgentNodeSet

    a, b, c = (_add_node(db, hostname=h) for h in ("a", "b", "c"))
    mgr, agent_id, model = _flavours(db)[flavour]
    start = _agent_revision(db, model, agent_id)

    r1 = mgr.set_nodes(agent_id, AgentNodeSet(node_ids=[a, b]))
    assert (r1.added, r1.removed, r1.config_revision) == ([a, b], [], start + 1)

    r2 = mgr.set_nodes(agent_id, AgentNodeSet(node_ids=[b, c], expected_revision=r1.config_revision))
    assert (r2.added, r2.removed, r2.config_revision) == ([c], [a], start + 2)
    assert sorted(mgr.get(agent_id).nodes) == [b, c]

    # Same set again: no change, no bump.
    r3 = mgr.set_nodes(agent_id, AgentNodeSet(node_ids=[c, b, b]))
    assert (r3.added, r3.removed, r3.config_revision) == ([], [], start + 2)

    # Empty list removes all.
    r4 = mgr.set_nodes(agent_id, AgentNodeSet(node_ids=[]))
    assert (r4.removed, r4.config_revision) == ([b, c], start + 3)
    assert mgr.get(agent_id).nodes == []


@pytest.mark.parametrize("flavour", [0, 1], ids=["telemetry", "collection"])
def test_set_nodes_rejects_unknown_ids_and_stale_revision_without_changes(db, flavour):
    from acex_devkit.models.agent_manifest import AgentNodeSet

    a = _add_node(db, hostname="a")
    mgr, agent_id, model = _flavours(db)[flavour]
    mgr.set_nodes(agent_id, AgentNodeSet(node_ids=[a]))
    rev = _agent_revision(db, model, agent_id)

    with pytest.raises(HTTPException) as exc:
        mgr.set_nodes(agent_id, AgentNodeSet(node_ids=[a, 9999]))
    assert exc.value.status_code == 422
    assert exc.value.detail["node_ids"] == [9999]

    with pytest.raises(HTTPException) as exc:
        mgr.set_nodes(agent_id, AgentNodeSet(node_ids=[], expected_revision=rev - 1))
    assert exc.value.status_code == 409

    with pytest.raises(HTTPException) as exc:
        mgr.set_nodes(424242, AgentNodeSet(node_ids=[]))
    assert exc.value.status_code == 404

    assert mgr.get(agent_id).nodes == [a]
    assert _agent_revision(db, model, agent_id) == rev


def test_set_nodes_keeps_rule_matches_covered(db):
    from acex_devkit.models.agent_manifest import AgentNodeSet
    from acex_devkit.models.telemetry_agent import TelemetryAgentMatchRuleCreate

    sto = _add_node(db, hostname="sto-r1")  # site "sto1"
    agent_id = _add_agent(db, node_ids=[sto], capabilities=["icmp"])
    tam = _manager(db)
    tam.add_rule(agent_id, TelemetryAgentMatchRuleCreate(site="sto"))

    tam.set_nodes(agent_id, AgentNodeSet(node_ids=[]))
    resp = tam.get(agent_id)
    assert (resp.nodes, resp.resolved_nodes) == ([], [sto])


def test_set_nodes_detects_concurrent_revision_change(db):
    """Revision moves between the read and the compare-and-set → 409, no partial write."""
    from acex.utils import agent_node_links
    from acex_devkit.models.agent_manifest import AgentNodeSet

    a = _add_node(db, hostname="a")
    agent_id = _add_agent(db, node_ids=[], capabilities=["icmp"])
    tam = _manager(db)

    real_select = agent_node_links.select

    def racing_select(*args):
        # Right after the current links are read, another writer bumps the revision.
        if args and getattr(args[0], "key", None) == "node_id" and args[0].class_ is TelemetryAgentNodeLink:
            with Session(db.engine) as s:
                s.get(TelemetryAgent, agent_id).config_revision += 1
                s.commit()
        return real_select(*args)

    agent_node_links.select = racing_select
    try:
        with pytest.raises(HTTPException) as exc:
            tam.set_nodes(agent_id, AgentNodeSet(node_ids=[a]))
    finally:
        agent_node_links.select = real_select
    assert exc.value.status_code == 409
    assert tam.get(agent_id).nodes == []


class _SecretCommunity(_CredentialManager):
    def __init__(self, community: str = "s3cret-community"):
        super().__init__()
        self.community = community

    def get_node_community(self, node_id: int):
        return self.community


def test_a_person_viewing_the_config_does_not_see_the_communities(db):
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["snmp"])
    tam = _manager(db, _SecretCommunity())

    viewed = tam.get_config(agent_id)
    assert "s3cret-community" not in viewed
    assert 'community = "«redacted»"' in viewed
    assert 'community = "s3cret-community"' in tam.get_config(agent_id, reveal_secrets=True)


def test_a_changed_community_reaches_the_agent_after_a_restart(db):
    """Nothing bumps the revision when a community changes, so what the backend compares by has to tell them apart."""
    nid = _add_node(db, hostname="r1")
    agent_id = _add_agent(db, node_ids=[nid], capabilities=["snmp"])
    _manager(db, _SecretCommunity("old")).get_config(agent_id, reveal_secrets=True)
    _acked(db, agent_id)
    before = _revision(db, agent_id)

    assert _manager(db, _SecretCommunity("old")).get(agent_id).config_revision == before
    assert _manager(db, _SecretCommunity("new")).get(agent_id).config_revision == before + 1
