"""Who created an object, who last changed it, and when, in what the API answers.

A response class that does not name the fields drops them silently, so each way out is called here, the way the
frontend calls it: the answer to create and to an edit, a read, and the list.
"""

from datetime import datetime

import pytest
from acex.models import Asset, AssetCluster, Contact, LogicalNode, Region, Site
from acex.models.collection_agent import CollectionAgent
from acex.models.credential import Credential
from acex.models.regions import AvailabilityZone
from acex.observability.agents.models import TelemetryAgent
from authorship_support import running_app
from sqlalchemy import text
from sqlmodel import Session

INVENTORY = "/api/v1/inventory"
FOUR = ("created_by", "updated_by", "created_at", "updated_at")
BY = ("created_by", "updated_by")
ASSET = {
    "vendor": "cisco",
    "hardware_model": "C9300",
    "os": "cisco_iosxe",
    "os_version": "17.9.4a",
    "serial_number": "S1",
}
CREDENTIAL = {"name": "lab", "credential_type": "userpass", "fields": {"username": "u", "password": "p"}}

#: What people manage, with all four columns: model, path, a body that makes one and a body that changes it.
OBJECTS = {
    "site": (Site, f"{INVENTORY}/sites", {"name": "sto"}, {"city": "Solna"}),
    "region": (Region, f"{INVENTORY}/regions", {"name": "emea"}, {"description": "Europe"}),
    "zone": (
        AvailabilityZone,
        f"{INVENTORY}/availability_zones",
        {"name": "dc-1", "region": "emea"},
        {"description": "Data centre 1"},
    ),
    "contact": (Contact, f"{INVENTORY}/contacts", {"name": "ann"}, {"email": "ann@example.com"}),
    "asset": (Asset, f"{INVENTORY}/assets", ASSET, {"serial_number": "S2"}),
    "cluster": (AssetCluster, f"{INVENTORY}/asset_clusters", {"name": "stack"}, {"name": "stack-2"}),
    "logical": (LogicalNode, f"{INVENTORY}/logical_nodes", {"hostname": "sw-1", "role": "core"}, {"role": "edge"}),
    "credential": (
        Credential,
        f"{INVENTORY}/credentials",
        CREDENTIAL,
        {"fields": {"username": "u", "password": "new"}},
    ),
    "collector": (CollectionAgent, f"{INVENTORY}/collection_agents", {"name": "collector"}, {"name": "collector-2"}),
    "telemetry": (TelemetryAgent, "/api/v1/observability/agents", {"name": "telemetry"}, {"name": "telemetry-2"}),
}
EVERY_OBJECT = pytest.mark.parametrize(("model", "path", "body", "change"), OBJECTS.values(), ids=list(OBJECTS))


@pytest.fixture
def api(tmp_path, monkeypatch):
    with running_app(tmp_path, monkeypatch) as client:
        yield client


def items(body):
    """The rows of a list, which some endpoints page and some do not."""
    return body["items"] if isinstance(body, dict) else body


def audit(body: dict, fields=FOUR) -> dict:
    """The audit fields of a response, with the ones it leaves out marked, so a missing one is not mistaken for None."""
    return {name: body.get(name, "<not in the response>") for name in fields}


def call(api, method, path, body, user):
    api.as_user(user)
    sent = getattr(api, method)(path, json=body)
    assert sent.status_code == 200, sent.text
    return sent.json()


def create(api, path, body):
    if path.endswith("/availability_zones"):  # a zone is in a region, which has to be there first
        call(api, "post", f"{INVENTORY}/regions", {"name": body["region"]}, "alice")
    return call(api, "post", path, body, "alice")


def edit(api, path, id, body):
    return call(api, "patch", f"{path}/{id}", body, "bob")


@EVERY_OBJECT
def should_say_who_made_it_and_who_changed_it_in_every_answer(api, model, path, body, change):
    made = create(api, path, body)

    read = api.get(f"{path}/{made['id']}").json()
    listed = [row for row in items(api.get(path).json()) if row["id"] == made["id"]]
    changed = edit(api, path, made["id"], change)

    assert audit(made, BY) == {"created_by": "alice", "updated_by": "alice"}
    assert datetime.fromisoformat(made["created_at"]) == datetime.fromisoformat(made["updated_at"])
    assert audit(read) == audit(made)
    assert [audit(row) for row in listed] == [audit(made)]
    assert audit(changed, BY) == {"created_by": "alice", "updated_by": "bob"}
    assert changed["created_at"] == made["created_at"]
    assert datetime.fromisoformat(changed["updated_at"]) > datetime.fromisoformat(made["created_at"])
    assert audit(api.get(f"{path}/{made['id']}").json()) == audit(changed)


@EVERY_OBJECT
def should_say_nobody_for_a_row_that_was_there_before_the_columns(api, model, path, body, change):
    # The migration leaves the old rows NULL: the fields are still there, and empty.
    made = create(api, path, body)
    with Session(api.engine.db.connection.engine) as session:
        columns = ", ".join(f"{name} = NULL" for name in FOUR)
        session.exec(text(f"UPDATE {model.__tablename__} SET {columns}"))
        session.commit()

    read = api.get(f"{path}/{made['id']}").json()
    listed = next(row for row in items(api.get(path).json()) if row["id"] == made["id"])

    assert audit(read) == audit(listed) == dict.fromkeys(FOUR)


class TestANodeInstance:
    """A pairing the user makes: it names who made and changed it, and shows the asset, the logical node and the
    management connections it pairs, which carry their own."""

    def should_say_who_made_and_changed_it_and_carry_the_audit_of_what_it_shows(self, api):
        asset = create(api, f"{INVENTORY}/assets", ASSET)
        logical = create(api, f"{INVENTORY}/logical_nodes", {"hostname": "sw-1", "role": "core"})
        node = create(
            api, f"{INVENTORY}/node_instances", {"asset_ref_id": asset["id"], "logical_node_id": logical["id"]}
        )
        connections = f"{INVENTORY}/management_connections"
        connection = create(api, connections, {"node_id": node["id"], "target_ip": "10.0.0.1"})

        read = api.get(f"{INVENTORY}/node_instances/{node['id']}").json()
        listed = next(row for row in items(api.get(f"{INVENTORY}/node_instances").json()) if row["id"] == node["id"])
        changed_node = edit(api, f"{INVENTORY}/node_instances", node["id"], {"admin_status": "active"})
        changed_connection = edit(api, connections, connection["id"], {"target_ip": "10.0.0.2"})

        assert audit(node, BY) == audit(read, BY) == audit(listed, BY) == {"created_by": "alice", "updated_by": "alice"}
        assert audit(changed_node, BY) == {"created_by": "alice", "updated_by": "bob"}
        assert audit(read["asset"]) == audit(asset)
        assert audit(read["logical_node"]) == audit(logical)
        assert audit(changed_connection, BY) == {"created_by": "alice", "updated_by": "bob"}
        nested = api.get(f"{INVENTORY}/node_instances/{node['id']}").json()["management_connections"]
        assert [audit(c) for c in nested] == [audit(changed_connection)]
        assert audit(api.get(f"{connections}/{connection['id']}").json()) == audit(changed_connection)
