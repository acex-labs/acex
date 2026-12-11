"""Who last changed an object when only the rows that belong to it changed.

The managers mark the object with `touch`, and only when something really changed: the edit pages send those lists back
with every save. What the system does to an agent, like raising its revision, is not the work of a user.
"""

import pytest
from acex.credentials.credential_manager import CredentialManager
from acex.database import Connection, DatabaseManager
from acex.inventory.asset_cluster_manager import AssetClusterManager
from acex.inventory.collection_agent_manager import CollectionAgentManager
from acex.models import AssetCluster, Node, authorship
from acex.models.collection_agent import CollectionAgent, CollectionAgentMatchRuleCreate
from acex.models.credential import Credential
from acex.observability.agents.manager import TelemetryAgentManager
from acex.observability.agents.models import TelemetryAgent
from acex_devkit.models.agent_manifest import AgentNodeSet
from acex_devkit.models.asset import AssetClusterCreate, AssetClusterUpdate
from acex_devkit.models.capability import TelemetryCapability
from acex_devkit.models.credential import CredentialCreate, CredentialUpdate
from acex_devkit.models.telemetry_agent import TelemetryAgentMatchRuleCreate, TelemetryAgentUpdate
from authorship_support import Clock, acting, add, stored
from cryptography.fernet import Fernet


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(authorship, "_now", clock)
    return clock


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="children.db"))
    manager.create_tables()
    return manager


def test_a_credential_names_the_user_who_sends_new_secrets_and_nobody_who_sends_none(db, clock):
    manager = CredentialManager(db, Fernet.generate_key().decode())
    fields = {"username": "u", "password": "p1"}
    with acting("alice"):
        id = manager.create(CredentialCreate(name="lab", credential_type="userpass", fields=fields)).id
    clock.later(hours=1)
    created = stored(db, Credential, id)

    with acting("bob"):
        manager.update(id, CredentialUpdate())
        manager.update(id, CredentialUpdate(name="lab", source="local"))
    assert stored(db, Credential, id) == created

    with acting("bob"):
        manager.update(id, CredentialUpdate(fields={"username": "u", "password": "p2"}))
    assert stored(db, Credential, id) == {**created, "updated_by": "bob", "updated_at": clock.now}


def test_a_cluster_names_the_user_who_changes_its_members_and_nobody_who_sends_them_back(db, clock):
    manager = AssetClusterManager(db)
    with acting("alice"):
        id = manager.create_cluster(AssetClusterCreate(name="stack", asset_ids=[1, 2, 3])).id
    clock.later(hours=1)
    created = stored(db, AssetCluster, id)

    with acting("bob"):
        manager.update_cluster(id, AssetClusterUpdate(name="stack", asset_ids=[1, 2, 3]))
        manager.update_cluster(id, AssetClusterUpdate())
    assert stored(db, AssetCluster, id) == created

    with acting("bob"):
        manager.update_cluster(id, AssetClusterUpdate(asset_ids=[1, 2]))
    assert stored(db, AssetCluster, id) == {**created, "updated_by": "bob", "updated_at": clock.now}


#: The two kinds of agent are managed the same way: an explicit node, a rule that matches nodes.
AGENTS = [
    pytest.param(CollectionAgentManager, CollectionAgent, CollectionAgentMatchRuleCreate, id="collection"),
    pytest.param(TelemetryAgentManager, TelemetryAgent, TelemetryAgentMatchRuleCreate, id="telemetry"),
]


@pytest.mark.parametrize(("manager", "model", "rule"), AGENTS)
def test_an_agent_names_the_user_who_changes_its_nodes_or_rules(db, clock, manager, model, rule):
    nodes = [add(db, Node(asset_ref_id=n, logical_node_id=n)) for n in (1, 2)]
    agent, manager = add(db, model(name="agent")), manager(db)
    clock.later(hours=1)

    def edited_by():
        return stored(db, model, agent)["updated_by"]

    with acting("bob"):
        manager.add_node(agent, nodes[0])
    assert edited_by() == "bob"
    with acting("carol"):
        manager.remove_node(agent, nodes[0])
    assert edited_by() == "carol"
    with acting("dave"):
        added = manager.add_rule(agent, rule(site="sto"))
    assert edited_by() == "dave"
    with acting("erin"):
        manager.remove_rule(agent, added.id)
    assert edited_by() == "erin"
    with acting("frank"):
        manager.set_nodes(agent, AgentNodeSet(node_ids=nodes))
    assert edited_by() == "frank"

    with acting("gina"):  # the same nodes again, in another order
        manager.set_nodes(agent, AgentNodeSet(node_ids=list(reversed(nodes))))
    assert edited_by() == "frank"


def test_a_telemetry_agent_names_the_user_who_changes_only_its_capabilities(db, clock):
    manager = TelemetryAgentManager(db)
    agent = add(db, TelemetryAgent(name="telegraf"))
    with acting("alice"):
        manager.update(agent, TelemetryAgentUpdate(capabilities=[TelemetryCapability.snmp]))
    clock.later(hours=1)
    before = stored(db, TelemetryAgent, agent)

    with acting("bob"):
        manager.update(agent, TelemetryAgentUpdate(capabilities=[TelemetryCapability.snmp]))
    assert stored(db, TelemetryAgent, agent) == before

    with acting("bob"):
        manager.update(agent, TelemetryAgentUpdate(capabilities=[TelemetryCapability.snmp, TelemetryCapability.icmp]))
    assert stored(db, TelemetryAgent, agent)["updated_by"] == "bob"


def test_raising_the_revision_of_an_agent_that_covers_an_edited_node_is_not_an_edit_of_the_agent(db, clock):
    manager = TelemetryAgentManager(db)
    with acting("alice"):
        agent = add(db, TelemetryAgent(name="telegraf"))
    before = stored(db, TelemetryAgent, agent)

    with acting("bob"):
        manager.bump_revisions({agent})

    assert stored(db, TelemetryAgent, agent) == before
