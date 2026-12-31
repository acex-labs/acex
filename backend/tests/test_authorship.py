"""Who created an object, who last changed it, and when.

A listener on the models fills `created_by`, `updated_by`, `created_at` and `updated_at` from the user of the request.
A change that changes nothing is not an edit, and neither is what machines write as part of their work.
"""

from datetime import UTC, datetime

import pytest
from acex import audit
from acex.api import auth
from acex.api.actor import bind_actor
from acex.database import Connection, DatabaseManager
from acex.models import Asset, AssetCluster, Contact, LogicalNode, Node, Region, Site, authorship
from acex.models.ai_agent import AIAgent, AIOrganizationContext
from acex.models.ai_skill import AISkill
from acex.models.authorship import ACTOR, OPERATIONAL, SYSTEM, AuthoredBy, touch
from acex.models.collection_agent import CollectionAgent
from acex.models.credential import Credential
from acex.models.management_connections import ManagementConnection
from acex.models.regions import AvailabilityZone
from acex.observability.agents.models import TelemetryAgent
from acex_devkit.models.node_response import NodeAdminStatus, NodeProvisionStatus
from authorship_support import Clock, acting, add, edit, given, running_app, stored
from fastapi import Depends, FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel

FIELDS = {"created_by", "updated_by", "created_at", "updated_at"}
#: The objects people manage get all four columns. A node keeps its own times, so it gets the two "by" columns.
FULL_TABLES = set("asset assetcluster site region contact logicalnode credential".split())
FULL_TABLES |= {
    "availability_zone",
    "collectionagent",
    "telemetryagent",
    "mgmt_connection",
    "ai_agent",
    "ai_organization_context",
    "notification_destination",
    "ai_skill",
}


def made(by, at):
    """What a new row records."""
    return {"created_by": by, "updated_by": by, "created_at": at, "updated_at": at}


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(authorship, "_now", clock)
    return clock


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="authorship.db"))
    manager.create_tables()
    return manager


def new_node(**fields):
    return Node(asset_ref_id=1, logical_node_id=1, **fields)


class TestANewRow:
    def should_name_the_user_and_the_time(self, db, clock):
        with acting("alice"):
            id = add(db, Site(name="sto"))

        assert stored(db, Site, id) == made("alice", clock.now)

    def should_name_the_system_when_nobody_is_acting(self, db, clock):
        id = add(db, Site(name="sto"))

        assert stored(db, Site, id) == made(SYSTEM, clock.now)

    def should_keep_what_was_given_and_let_the_last_edit_follow_it(self, db):
        imported_at = datetime(2020, 1, 1, tzinfo=UTC)

        with acting("alice"):
            id = add(db, given(Site(name="sto"), created_by="importer", created_at=imported_at))

        assert stored(db, Site, id) == made("importer", imported_at)


class TestAnEdit:
    @pytest.fixture
    def site(self, db, clock):
        with acting("alice"):
            id = add(db, Site(name="sto", display_name="Stockholm"))
        clock.later(hours=2)
        return id

    @pytest.mark.parametrize("user", ["bob", "alice"])
    def should_name_the_editor_and_the_time_of_a_real_change(self, db, clock, site, user):
        created = stored(db, Site, site)

        with acting(user):
            edit(db, Site, site, display_name="Stockholm HQ")

        assert stored(db, Site, site) == {**created, "updated_by": user, "updated_at": clock.now}

    def should_leave_the_editor_alone_when_nobody_is_acting(self, db, site):
        before = stored(db, Site, site)

        edit(db, Site, site, display_name="Changed by a loop")

        assert stored(db, Site, site) == before

    def should_let_an_editor_that_was_given_win(self, db, site):
        with acting("bob"), Session(db.connection.engine) as session:
            row = session.get(Site, site)
            row.city = "Solna"
            session.add(given(row, updated_by="importer"))
            session.commit()

        assert stored(db, Site, site)["updated_by"] == "importer"


class TestANodeEdit:
    """A node has its own times, so it only gets the two who columns."""

    @pytest.fixture
    def node(self, db, clock):
        with acting("alice"):
            return add(db, new_node())

    def should_name_the_editor_of_a_change_to_the_node(self, db, node):
        with acting("bob"):
            edit(db, Node, node, admin_status=NodeAdminStatus.active)

        row = stored(db, Node, node)
        assert (row["created_by"], row["updated_by"], row["updated_at"]) == ("alice", "bob", None)

    @pytest.mark.parametrize(
        "change",
        [
            {"provision_status": NodeProvisionStatus.provisioning},
            {"ztp_previous_status": NodeProvisionStatus.adopted, "provision_status": NodeProvisionStatus.enrolled},
        ],
    )
    def should_not_count_what_zero_touch_provisioning_writes(self, db, node, change):
        with acting("bob"):
            edit(db, Node, node, **change)

        assert stored(db, Node, node)["updated_by"] == "alice"

    def should_not_count_the_time_the_node_stamps_itself(self, db, node, clock):
        with acting("bob"):
            edit(db, Node, node, updated_at=clock.later(hours=1))

        assert stored(db, Node, node)["updated_by"] == "alice"


def test_touch_does_nothing_when_nobody_is_acting(db, clock):
    with acting("alice"):
        site = add(db, Site(name="sto"))
    before = stored(db, Site, site)

    with Session(db.connection.engine) as session:
        touch(session, session.get(Site, site))
        session.commit()

    assert stored(db, Site, site) == before


def test_the_columns_are_not_fields_so_no_request_body_can_set_them():
    assert not FIELDS & set(Site.model_fields)
    assert not {"created_by", "updated_by"} & set(Node.model_fields)


#: A row of each object people manage, and a change to it that a person makes.
SAMPLES = {
    "asset": (
        lambda: Asset(
            vendor="cisco", os="cisco_iosxe", os_version="17.9.4a", hardware_model="C9300", serial_number="S1"
        ),
        {"hardware_model": "C9500"},
    ),
    "assetcluster": (lambda: AssetCluster(name="stack-1"), {"name": "stack-2"}),
    "site": (lambda: Site(name="sto"), {"city": "Solna"}),
    "region": (lambda: Region(name="emea"), {"description": "Europe"}),
    "availability_zone": (lambda: AvailabilityZone(name="dc-1", region_id=1), {"description": "Data centre 1"}),
    "contact": (lambda: Contact(name="ann"), {"email": "ann@example.com"}),
    "logicalnode": (lambda: LogicalNode(hostname="sw-1", role="core"), {"role": "edge"}),
    "credential": (lambda: Credential(name="lab", credential_type="userpass"), {"vault_path": "secret/lab"}),
    "collectionagent": (lambda: CollectionAgent(name="collector"), {"description": "Stockholm"}),
    "telemetryagent": (lambda: TelemetryAgent(name="telegraf"), {"syslog_port": 1514}),
    "mgmt_connection": (lambda: ManagementConnection(id=1, node_id=1), {"target_ip": "10.0.0.1"}),
    "ai_agent": (lambda: AIAgent(name="noc", client_id="acex-agent-noc"), {"description": "NOC"}),
    "ai_organization_context": (lambda: AIOrganizationContext(id=1, text="We are ACME."), {"text": "We are ACME Inc."}),
    "ai_skill": (lambda: AISkill(name="naming", description="How nodes are named."), {"instructions": "Sites first."}),
}


@pytest.mark.parametrize(("sample", "change"), SAMPLES.values(), ids=list(SAMPLES))
def test_every_object_people_manage_names_who_made_it_and_who_changed_it(db, clock, sample, change):
    row = sample()
    model = type(row)
    with acting("alice"):
        id = add(db, row)
    created = made("alice", clock.now)
    assert stored(db, model, id) == created
    clock.later(hours=1)

    with Session(db.connection.engine) as session:
        same = {key: getattr(session.get(model, id), key) for key in change}
    with acting("bob"):
        edit(db, model, id, **same)
    assert stored(db, model, id) == created, "a change that changes nothing is not an edit"

    with acting("bob"):
        edit(db, model, id, **change)
    assert stored(db, model, id) == {**created, "updated_by": "bob", "updated_at": clock.now}


@pytest.mark.parametrize(
    ("sample", "poll"),
    [
        (lambda: CollectionAgent(name="collector"), "last_manifest_poll"),
        (lambda: TelemetryAgent(name="telegraf"), "last_config_poll"),
    ],
    ids=["collectionagent", "telemetryagent"],
)
def test_what_an_agent_writes_when_it_polls_and_acknowledges_is_not_an_edit(db, clock, sample, poll):
    row = sample()
    model = type(row)
    with acting("alice"):
        id = add(db, row)
    before = stored(db, model, id)
    clock.later(hours=1)
    work = {"config_revision": 5, "acked_revision": 5, "acked_at": "2026-12-08 10:00:00", "agent_version": "0.19.1"}

    with acting("collector-service-account"):
        edit(db, model, id, **work, **{poll: "2026-12-08 10:00:00"})

    assert stored(db, model, id) == before


class TestWhichTablesRecordAuthorship:
    def should_use_the_mixins_on_those_tables_and_no_others(self):
        with_mixin = {
            mapper.local_table.name for mapper in SQLModel._sa_registry.mappers if issubclass(mapper.class_, AuthoredBy)
        }

        assert with_mixin == FULL_TABLES | {"node"}

    def should_only_ignore_columns_that_exist(self):
        # A misspelt column would never be ignored, and the machine that writes it would be named as an editor.
        for table, columns in OPERATIONAL.items():
            assert columns <= set(SQLModel.metadata.tables[table].c.keys()), table


def test_the_system_is_named_as_in_the_audit_log():
    assert SYSTEM == audit.SYSTEM


class TestTheUserOfARequest:
    """`bind_actor` makes the user of a request the one that is named, in every kind of endpoint."""

    @pytest.fixture
    def app(self):
        app = FastAPI(dependencies=[Depends(bind_actor)])
        app.state.claims = {}
        app.dependency_overrides[auth.get_current_user] = lambda: app.state.claims

        @app.get("/sync")
        def sync() -> str | None:
            return ACTOR.get()

        @app.get("/async")
        async def asynchronous() -> str | None:
            return ACTOR.get()

        @app.get("/threadpool")
        async def threadpool() -> str | None:
            return await run_in_threadpool(ACTOR.get)

        return app

    @pytest.mark.parametrize("path", ["sync", "async", "threadpool"])
    def should_be_seen_by_the_endpoint(self, app, path):
        app.state.claims = {"sub": "s-1", "preferred_username": "alice"}

        assert TestClient(app).get(f"/{path}").json() == "alice"

    @pytest.mark.parametrize(
        ("claims", "name"),
        [({"sub": "s-1", "preferred_username": "alice"}, "alice"), ({"sub": "s-1"}, "s-1"), ({}, "anonymous")],
    )
    def should_name_the_user_the_way_the_audit_log_does(self, app, claims, name):
        app.state.claims = claims

        assert TestClient(app).get("/async").json() == name


class TestOverHttp:
    """The whole app, the way the frontend calls it."""

    @pytest.fixture
    def api(self, tmp_path, monkeypatch):
        with running_app(tmp_path, monkeypatch) as client:
            yield client

    SITES = "/api/v1/inventory/sites"

    def should_not_count_a_patch_with_every_field_unchanged(self, api):
        # The edit page sends back the whole object it was shown.
        api.as_user("alice")
        site = api.post(self.SITES, json={"name": "sto", "display_name": "Stockholm"}).json()
        before = stored(api.engine.db, Site, site["id"])
        api.as_user("bob")

        assert api.patch(f"{self.SITES}/{site['id']}", json=site).status_code == 200

        assert stored(api.engine.db, Site, site["id"]) == before

    def should_ignore_the_columns_in_a_body(self, api):
        api.as_user("alice")

        site = api.post(self.SITES, json={"name": "sto", "created_by": "mallory", "updated_by": "mallory"}).json()
        api.patch(f"{self.SITES}/{site['id']}", json={"city": "Solna", "updated_by": "mallory"})

        row = stored(api.engine.db, Site, site["id"])
        assert (row["created_by"], row["updated_by"]) == ("alice", "alice")

    def should_not_name_an_agent_that_polls_and_acknowledges(self, api):
        agents = "/api/v1/inventory/collection_agents"
        api.as_user("alice")
        agent = api.post(agents, json={"name": "collector"}).json()
        before = stored(api.engine.db, CollectionAgent, agent["id"])
        api.as_user("collector-service-account")

        assert api.get(f"{agents}/{agent['id']}/manifest").status_code == 200
        assert api.post(f"{agents}/{agent['id']}/ack", json={"config_revision": 0}).status_code == 200

        assert stored(api.engine.db, CollectionAgent, agent["id"]) == before
