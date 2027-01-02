"""Tickets: the `local` provider, what ACE-X keeps beside any provider's tickets, the notifications, the Fuji stub and
the API."""

from dataclasses import dataclass, field

import pytest
from acex.api import auth
from acex.api.routers import tickets as tickets_router
from acex.models.notification import NotificationDestination
from acex.notifications import DestinationInvalid
from acex.settings.sections import NotificationSettings
from acex.tickets import LocalTicketProvider, TicketManager, TicketNotifier, TicketProviders, UnknownTicketProvider
from acex.tickets.fuji import FujiTicketProvider
from acex_devkit.models.ticket_notification import TicketNotificationRule
from acex_devkit.tickets import (
    Actor,
    ActorKind,
    Assignee,
    AssigneeKind,
    TicketCommentCreate,
    TicketCreate,
    TicketEntity,
    TicketPriority,
    TicketReport,
    TicketStatus,
    TicketUpdate,
    TicketView,
    TicketVisibility,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

ALICE = {
    "preferred_username": "alice",
    "name": "Alice",
    "email": "alice@acme.se",
    "email_verified": True,
    "groups": ["/noc"],
}
BOB = {"preferred_username": "bob", "name": "Bob", "email": "bob@acme.se", "email_verified": True}
ALERTS = {"preferred_username": "service-account-alertmanager", "client_id": "alertmanager"}
GRABBEN = {"preferred_username": "service-account-acex-agent-grabben", "client_id": "acex-agent-grabben"}


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session

    def destination(self, name: str) -> int:
        with Session(self.engine) as session:
            row = NotificationDestination(name=name, kind="slack")
            session.add(row)
            session.commit()
            return row.id


@dataclass
class _Agent:
    name: str
    client_id: str
    enabled: bool = True


class _Agents:
    def list(self):
        return [_Agent("Grabben", "acex-agent-grabben"), _Agent("Sover", "acex-agent-sover", enabled=False)]


@dataclass
class _Notifications:
    """The notification manager as the tickets use it: what was sent, to whom."""

    sent: list = field(default_factory=list)
    ids: set = field(default_factory=set)

    def check(self, ids):
        missing = set(ids) - self.ids
        if missing:
            raise DestinationInvalid(f"No notification destination with id {', '.join(map(str, sorted(missing)))}.")

    def send(self, source_kind, source_id, notification, destination_ids, sent_by):
        self.sent.append((source_kind, source_id, notification, destination_ids, sent_by))


class _Lab:
    def __init__(self):
        self.db = _Db()
        self.notifications = _Notifications()
        self.notifier = TicketNotifier(
            self.db, self.notifications, NotificationSettings(web_url="https://acex.acme.se")
        )
        self.tickets = TicketManager(self.db, LocalTicketProvider(self.db), self.notifier, _Agents())

    def destination(self, name: str, **rule) -> int:
        id = self.db.destination(name)
        self.notifications.ids.add(id)
        rules = [r.model_dump() for r in self.notifier.rules()]
        rules = [TicketNotificationRule(**{k: v for k, v in r.items() if k != "destination_name"}) for r in rules]
        self.notifier.set_rules([*rules, TicketNotificationRule(destination_id=id, **rule)])
        return id

    def summaries(self) -> list[str]:
        return [notification.summary.split("\n")[0] for _, _, notification, _, _ in self.notifications.sent]


class TestTheLocalProvider:
    def test_a_ticket_is_made_read_and_listed_in_the_views(self):
        lab = _Lab()
        mine, _ = lab.tickets.create(
            TicketCreate(title="Uplink down", assignee=Assignee(kind=AssigneeKind.group, ref="noc")), BOB
        )
        lab.tickets.create(TicketCreate(title="Asked by Alice"), ALICE)
        assert mine.requester.name == "Bob" and mine.status == TicketStatus.open
        assert [t.title for t in lab.tickets.list(TicketView.assigned, ALICE).items] == ["Uplink down"]
        assert [t.title for t in lab.tickets.list(TicketView.requested, ALICE).items] == ["Asked by Alice"]
        assert len(lab.tickets.list(TicketView.open, BOB).items) == 2

    def test_a_resolved_ticket_leaves_the_open_views_but_not_all(self):
        lab = _Lab()
        ticket, _ = lab.tickets.create(TicketCreate(title="Done soon"), ALICE)
        lab.tickets.update(ticket.id, TicketUpdate(status=TicketStatus.resolved), ALICE)
        assert lab.tickets.list(TicketView.open, ALICE).items == []
        assert [t.id for t in lab.tickets.list(TicketView.all, ALICE).items] == [ticket.id]

    def test_changes_and_comments_make_the_timeline(self):
        lab = _Lab()
        ticket, _ = lab.tickets.create(TicketCreate(title="Slow site"), ALICE)
        lab.tickets.update(
            ticket.id,
            TicketUpdate(priority=TicketPriority.high, assignee=Assignee(kind=AssigneeKind.person, ref="bob@acme.se")),
            ALICE,
        )
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="Looking", visibility=TicketVisibility.internal), BOB)
        lab.tickets.update(ticket.id, TicketUpdate(assignee=None), BOB)
        events = lab.tickets.events(ticket.id, ALICE)
        assert [(e.kind.value, e.author.name, e.old, e.new) for e in events] == [
            ("created", "Alice", None, None),
            ("priority", "Alice", "normal", "high"),
            ("assignment", "Alice", None, "bob@acme.se"),
            ("comment", "Bob", None, None),
            ("assignment", "Bob", "bob@acme.se", None),
        ]
        assert events[3].visibility == TicketVisibility.internal and events[3].text == "Looking"

    def test_a_ticket_that_is_not_there_is_not_found(self):
        from acex_devkit.tickets import TicketNotFound

        with pytest.raises(TicketNotFound):
            _Lab().tickets.get("404", ALICE)

    def test_the_views_are_paged(self):
        lab = _Lab()
        for n in range(3):
            lab.tickets.create(TicketCreate(title=f"T{n}"), ALICE)
        first = lab.tickets.list(TicketView.all, ALICE, limit=2)
        second = lab.tickets.list(TicketView.all, ALICE, limit=2, cursor=first.next_cursor)
        assert len(first.items) == 2 and len(second.items) == 1 and second.next_cursor is None


class TestWhoActs:
    def test_a_person_is_known_by_name_verified_email_and_groups(self):
        actor = _Lab().tickets.actor(ALICE)
        assert (actor.kind, actor.name, actor.email, actor.ref, actor.groups) == (
            ActorKind.person,
            "Alice",
            "alice@acme.se",
            "alice",
            ["noc"],
        )

    def test_an_email_that_is_not_verified_is_not_used(self):
        assert _Lab().tickets.actor({**BOB, "email_verified": False}).email is None

    def test_an_agent_is_known_by_its_client_and_another_machine_is_the_system(self):
        lab = _Lab()
        assert lab.tickets.actor(GRABBEN) == Actor(kind=ActorKind.agent, name="Grabben", ref="acex-agent-grabben")
        assert lab.tickets.actor(ALERTS) == Actor(kind=ActorKind.system, name="alertmanager", ref="alertmanager")

    def test_agents_are_offered_as_assignees(self):
        found = _Lab().tickets.assignees("grab", ALICE)
        assert Assignee(kind=AssigneeKind.agent, ref="Grabben") in found
        assert all(a.ref != "Sover" for a in _Lab().tickets.assignees("", ALICE))


class TestWhatAceXKeeps:
    def test_a_report_that_comes_again_is_added_to_its_open_ticket(self):
        lab = _Lab()
        report = TicketReport(title="BGP down on r1", fingerprint="alert-123", source="alertmanager")
        first, new = lab.tickets.report(report, ALERTS)
        again, new_again = lab.tickets.report(report, ALERTS)
        assert new and not new_again and again.id == first.id
        assert [e.kind.value for e in lab.tickets.events(first.id, ALICE)] == ["created", "comment"]
        assert first.source == "alertmanager"

    def test_once_its_ticket_is_resolved_the_same_report_makes_another(self):
        lab = _Lab()
        report = TicketReport(title="BGP down on r1", fingerprint="alert-123", source="alertmanager")
        first, _ = lab.tickets.report(report, ALERTS)
        lab.tickets.update(first.id, TicketUpdate(status=TicketStatus.resolved), ALICE)
        second, new = lab.tickets.report(report, ALERTS)
        assert new and second.id != first.id

    def test_the_nodes_and_sites_of_a_ticket_are_kept_and_found(self):
        lab = _Lab()
        entities = [TicketEntity(kind="node", ref="12"), TicketEntity(kind="site", ref="3")]
        ticket, _ = lab.tickets.create(TicketCreate(title="Node 12 flaps", entities=entities), ALICE)
        assert lab.tickets.get(ticket.id, ALICE).entities == entities
        assert [t.id for t in lab.tickets.tickets_of("node", "12", ALICE)] == [ticket.id]
        assert lab.tickets.tickets_of("node", "13", ALICE) == []


class TestNotifications:
    def test_each_destination_hears_what_its_rule_says(self):
        lab = _Lab()
        everything = lab.destination("noc", internal=True)
        quiet = lab.destination("customer", commented=False, min_priority=TicketPriority.high)
        ticket, _ = lab.tickets.create(TicketCreate(title="Uplink down", priority=TicketPriority.high), ALICE)
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="Internal", visibility=TicketVisibility.internal), BOB)
        lab.tickets.update(ticket.id, TicketUpdate(status=TicketStatus.resolved), BOB)
        heard = [(n.summary.split("\n")[0], ids) for _, _, n, ids, _ in lab.notifications.sent]
        assert heard == [
            ("**Alice** made the ticket.", [everything, quiet]),
            ("**Bob** added an internal comment:", [everything]),
            ("**Bob** set the status to **resolved** (it was open).", [everything, quiet]),
        ]

    def test_a_low_priority_ticket_is_not_told_to_a_destination_that_wants_high(self):
        lab = _Lab()
        lab.destination("customer", min_priority=TicketPriority.high)
        lab.tickets.create(TicketCreate(title="Cosmetic"), ALICE)
        assert lab.notifications.sent == []

    def test_a_repeated_report_is_told_only_to_those_who_want_it(self):
        lab = _Lab()
        lab.destination("noc")
        wants = lab.destination("flood", repeated=True)
        report = TicketReport(title="BGP down", fingerprint="f", source="alertmanager")
        lab.tickets.report(report, ALERTS)
        lab.tickets.report(report, ALERTS)
        source_kind, _, message, ids, sent_by = lab.notifications.sent[-1]
        assert ids == [wants] and message.summary.startswith("It was reported again by alertmanager")
        assert source_kind == "ticket" and sent_by == "alertmanager"

    def test_the_message_links_to_the_ticket_in_acex(self):
        lab = _Lab()
        lab.destination("noc")
        ticket, _ = lab.tickets.create(TicketCreate(title="Link me"), ALICE)
        message = lab.notifications.sent[0][2]
        assert message.link == f"https://acex.acme.se/tickets/{ticket.id}" and message.title == f"#{ticket.id} Link me"

    def test_rules_name_destinations_that_exist_once(self):
        lab = _Lab()
        with pytest.raises(DestinationInvalid):
            lab.notifier.set_rules([TicketNotificationRule(destination_id=99)])
        id = lab.destination("noc")
        with pytest.raises(ValueError, match="more than one rule"):
            lab.notifier.set_rules([TicketNotificationRule(destination_id=id)] * 2)


class TestProviders:
    def test_local_is_the_default_and_an_unknown_provider_is_refused(self):
        assert isinstance(TicketProviders(_Db()).make("local"), LocalTicketProvider)
        with pytest.raises(UnknownTicketProvider, match="There are: fuji, local"):
            TicketProviders(_Db()).make("jira")

    def test_fuji_reads_its_settings_from_its_own_prefix(self, monkeypatch):
        monkeypatch.setenv("ACEX_TICKETS_FUJI_BASE_URL", "https://fuji.acebit.se/api")
        monkeypatch.setenv("ACEX_TICKETS_FUJI_TOKEN", "s3cret")
        monkeypatch.setenv("ACEX_TICKETS_FUJI_CUSTOMER", "acme")
        fuji = TicketProviders(_Db()).make("fuji")
        assert isinstance(fuji, FujiTicketProvider)
        assert (fuji.settings.base_url, fuji.settings.token.get_secret_value(), fuji.settings.customer) == (
            "https://fuji.acebit.se/api",
            "s3cret",
            "acme",
        )

    def test_the_fuji_stub_says_what_it_does_not_do_yet(self, monkeypatch):
        monkeypatch.setenv("ACEX_TICKETS_FUJI_BASE_URL", "https://fuji.acebit.se/api")
        monkeypatch.setenv("ACEX_TICKETS_FUJI_TOKEN", "s3cret")
        fuji = TicketProviders(_Db()).make("fuji")
        with pytest.raises(NotImplementedError, match="does not implement create yet"):
            fuji.create(TicketCreate(title="x"), Actor(kind=ActorKind.person, name="Alice"))


class TestTheApi:
    @staticmethod
    def client(lab: _Lab, claims: dict = ALICE) -> TestClient:
        app = FastAPI()
        app.include_router(tickets_router.create_router(type("Engine", (), {"tickets": lab.tickets})))
        app.dependency_overrides[auth.get_current_user] = lambda: claims  # the permissions are tested elsewhere
        return TestClient(app)

    def test_it_makes_reads_changes_and_comments_a_ticket(self):
        lab = _Lab()
        client = self.client(lab)
        made = client.post("/api/v1/tickets", json={"title": "Uplink down", "entities": [{"kind": "node", "ref": "7"}]})
        assert made.status_code == 201
        id = made.json()["id"]
        assert client.get(f"/api/v1/tickets/{id}").json()["entities"] == [{"kind": "node", "ref": "7"}]
        assert client.patch(f"/api/v1/tickets/{id}", json={"status": "in_progress"}).json()["status"] == "in_progress"
        assert client.post(f"/api/v1/tickets/{id}/comments", json={"text": "On it"}).status_code == 201
        kinds = [e["kind"] for e in client.get(f"/api/v1/tickets/{id}/events").json()]
        assert kinds == ["created", "status", "comment"]
        assert [t["id"] for t in client.get("/api/v1/tickets?view=requested").json()["items"]] == [id]
        assert [t["id"] for t in client.get("/api/v1/tickets/concerning?kind=node&ref=7").json()] == [id]

    def test_a_machine_reports_and_the_same_fingerprint_answers_200(self):
        lab = _Lab()
        client = self.client(lab, ALERTS)
        body = {"title": "BGP down", "fingerprint": "abc", "source": "alertmanager"}
        assert client.post("/api/v1/tickets/reports", json=body).status_code == 201
        assert client.post("/api/v1/tickets/reports", json=body).status_code == 200

    def test_it_tells_what_the_provider_is_and_refuses_what_is_not_there(self):
        client = self.client(_Lab())
        assert client.get("/api/v1/tickets/provider").json()["name"] == "local"
        assert client.get("/api/v1/tickets/999").status_code == 404
        assert client.post("/api/v1/tickets", json={"title": ""}).status_code == 422

    def test_the_notification_rules_are_read_and_replaced(self):
        lab = _Lab()
        id = lab.db.destination("noc")
        lab.notifications.ids.add(id)
        client = self.client(lab)
        put = client.put("/api/v1/tickets/notification_rules", json=[{"destination_id": id, "min_priority": "high"}])
        assert put.status_code == 200 and put.json()[0]["destination_name"] == "noc"
        assert client.get("/api/v1/tickets/notification_rules").json()[0]["min_priority"] == "high"
        assert client.put("/api/v1/tickets/notification_rules", json=[{"destination_id": 99}]).status_code == 422

    def test_a_provider_that_does_not_do_it_yet_answers_501(self, monkeypatch):
        monkeypatch.setenv("ACEX_TICKETS_FUJI_BASE_URL", "https://fuji.acebit.se/api")
        monkeypatch.setenv("ACEX_TICKETS_FUJI_TOKEN", "s3cret")
        lab = _Lab()
        lab.tickets.provider = TicketProviders(lab.db).make("fuji")
        assert self.client(lab).get("/api/v1/tickets").status_code == 501
