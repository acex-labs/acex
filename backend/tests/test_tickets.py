"""Tickets: the `local` provider, what ACE-X keeps beside any provider's tickets, the notifications, the Fuji stub and
the API."""

from dataclasses import dataclass, field

import pytest
from acex.api import auth
from acex.api.routers import tickets as tickets_router
from acex.models.ai_run import AIRun
from acex.models.notification import NotificationDestination
from acex.notifications import DestinationInvalid
from acex.settings.sections import NotificationSettings, TicketSettings
from acex.tickets import (
    LocalTicketProvider,
    TicketFeed,
    TicketManager,
    TicketNotifier,
    TicketProviders,
    TicketWork,
    UnknownTicketProvider,
)
from acex.tickets.fuji import FujiTicketProvider
from acex_devkit.models.ticket_notification import TicketNotificationRule
from acex_devkit.tickets import (
    Actor,
    ActorKind,
    Assignee,
    AssigneeKind,
    TicketAudience,
    TicketCapabilities,
    TicketChanges,
    TicketCommentCreate,
    TicketCreate,
    TicketEntity,
    TicketEvent,
    TicketEventKind,
    TicketFinish,
    TicketNotFound,
    TicketOutcome,
    TicketPriority,
    TicketRefused,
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
CAROL = {"preferred_username": "carol", "name": "Carol", "email": "carol@acme.se", "email_verified": True}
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
    id: int
    name: str
    client_id: str
    enabled: bool = True
    #: What its identity holds.
    permissions: tuple = ("tickets.read", "tickets.write")


@dataclass
class _Verification:
    ok: bool
    permissions: list
    error: str | None = None


class _Agents:
    AGENTS = [
        _Agent(1, "Grabben", "acex-agent-grabben"),
        _Agent(2, "Sover", "acex-agent-sover", enabled=False),
        _Agent(3, "Läsaren", "acex-agent-lasaren", permissions=("tickets.read",)),
        _Agent(4, "Tösen", "acex-agent-tosen"),
    ]

    def list(self):
        return self.AGENTS

    async def verify(self, id):
        agent = next(a for a in self.AGENTS if a.id == id)
        return _Verification(ok=True, permissions=list(agent.permissions))


class _Runs:
    """The runs of the agents as the tickets start them: each kept as a run row, ended by hand."""

    def __init__(self, db):
        self.db = db
        self.started: list[dict] = []
        self.on_ended: list = []

    def start(self, agent_id, task, started_by, destination_ids=None, max_rounds=None, made=None, trigger="manual"):
        with Session(self.db.engine) as session:
            run = AIRun(
                agent_name=str(agent_id),
                revision=1,
                acex_version="test",
                started_by=started_by,
                trigger=trigger,
                task=task,
                step=1,
                max_rounds=max_rounds or 50,
            )
            session.add(run)
            session.commit()
            run_id = run.id
        made(run_id)
        turn = {"agent_id": agent_id, "task": task, "by": started_by, "rounds": max_rounds, "trigger": trigger}
        self.started.append({**turn, "id": run_id})

    def end(self, run_id: int, summary: str | None = None, error: str | None = None):
        with Session(self.db.engine) as session:
            run = session.get(AIRun, run_id)
            run.state, run.summary, run.error = ("failed" if error else "succeeded"), summary, error
            session.add(run)
            session.commit()
        for listener in self.on_ended:
            listener(run_id)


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
    def __init__(self, **ticket_settings):
        self.db = _Db()
        self.notifications = _Notifications()
        self.notifier = TicketNotifier(
            self.db, self.notifications, NotificationSettings(web_url="https://acex.acme.se")
        )
        self.tickets = TicketManager(self.db, LocalTicketProvider(self.db), self.notifier, _Agents())
        self.runs = _Runs(self.db)
        self.tickets.work = TicketWork(self.tickets, self.runs, TicketSettings(**ticket_settings))
        self.runs.on_ended.append(self.tickets.work.ended)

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
        lab.tickets.create(TicketCreate(title="Asked by Alice", audience=TicketAudience.organization), ALICE)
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
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="Looking"), BOB)
        lab.tickets.update(ticket.id, TicketUpdate(assignee=None), BOB)
        events = lab.tickets.events(ticket.id, ALICE)
        assert [(e.kind.value, e.author.name, e.old, e.new) for e in events] == [
            ("created", "Alice", None, None),
            ("priority", "Alice", "normal", "high"),
            ("assignment", "Alice", None, "bob@acme.se"),
            ("comment", "Bob", None, None),
            ("assignment", "Bob", "bob@acme.se", None),
        ]
        assert events[3].text == "Looking"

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


class TestWhoSees:
    NOC = Assignee(kind=AssigneeKind.group, ref="noc")

    def test_a_private_ticket_is_not_there_for_anyone_else(self):
        lab = _Lab()
        private = TicketAudience.private
        ticket, _ = lab.tickets.create(
            TicketCreate(title="Mine", entities=[TicketEntity(kind="node", ref="1")], audience=private), BOB
        )
        with pytest.raises(TicketNotFound):
            lab.tickets.get(ticket.id, CAROL)
        with pytest.raises(TicketNotFound):
            lab.tickets.comment(ticket.id, TicketCommentCreate(text="Hi"), CAROL)
        assert lab.tickets.list(TicketView.all, CAROL).items == []
        assert lab.tickets.tickets_of("node", "1", CAROL) == []
        assert lab.tickets.get(ticket.id, BOB).you.requester

    def test_whom_it_is_assigned_to_sees_it_also_as_a_member_of_the_group(self):
        lab = _Lab()
        ticket, _ = lab.tickets.create(
            TicketCreate(title="For the NOC", assignee=self.NOC, audience=TicketAudience.private), BOB
        )
        seen = lab.tickets.get(ticket.id, ALICE)
        assert seen.you.assignee and not seen.you.requester
        assert [t.id for t in lab.tickets.list(TicketView.open, ALICE).items] == [ticket.id]

    def test_an_organization_ticket_is_seen_by_all_but_its_internal_comments_by_the_assignee(self):
        lab = _Lab()
        ticket, _ = lab.tickets.create(
            TicketCreate(title="Shared", assignee=self.NOC, audience=TicketAudience.organization), BOB
        )
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="Ours", visibility=TicketVisibility.internal), ALICE)
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="Everyone's"), CAROL)
        texts = {
            who["name"]: [e.text for e in lab.tickets.events(ticket.id, who) if e.text] for who in (ALICE, BOB, CAROL)
        }
        assert texts == {"Alice": ["Ours", "Everyone's"], "Bob": ["Everyone's"], "Carol": ["Everyone's"]}
        with pytest.raises(TicketRefused):
            lab.tickets.comment(ticket.id, TicketCommentCreate(text="x", visibility=TicketVisibility.internal), CAROL)

    def test_only_the_requester_and_the_assignee_change_who_sees_it(self):
        lab = _Lab()
        ticket, _ = lab.tickets.create(TicketCreate(title="Shared", audience=TicketAudience.organization), BOB)
        assert lab.tickets.get(ticket.id, CAROL).audience == TicketAudience.organization
        with pytest.raises(TicketRefused):
            lab.tickets.update(ticket.id, TicketUpdate(audience=TicketAudience.private), CAROL)
        assert lab.tickets.update(ticket.id, TicketUpdate(audience=TicketAudience.private), BOB).audience == "private"
        with pytest.raises(TicketNotFound):
            lab.tickets.get(ticket.id, CAROL)
        assert [e.kind.value for e in lab.tickets.events(ticket.id, BOB)] == ["created"]

    def test_a_ticket_whose_maker_does_not_say_is_the_organizations(self):
        lab = _Lab()
        ticket, _ = lab.tickets.create(TicketCreate(title="Open to all"), BOB)
        assert lab.tickets.get(ticket.id, CAROL).audience == TicketAudience.organization

    def test_a_page_is_filled_past_the_tickets_the_caller_does_not_see(self):
        lab = _Lab()
        carols, _ = lab.tickets.create(TicketCreate(title="Carol's"), CAROL)
        for n in range(5):
            lab.tickets.create(TicketCreate(title=f"Bob's {n}", audience=TicketAudience.private), BOB)
        page = lab.tickets.list(TicketView.all, CAROL, limit=2)
        assert [t.id for t in page.items] == [carols.id] and page.next_cursor is None


class TestAgentsWorkTickets:
    GRABBEN = Assignee(kind=AssigneeKind.agent, ref="Grabben")

    def assigned(self, lab: _Lab, **fields):
        ticket, _ = lab.tickets.create(
            TicketCreate(title="Node 12 flaps", description="Since 09:00.", assignee=self.GRABBEN, **fields), ALICE
        )
        return ticket

    def test_assigning_an_agent_starts_a_turn_with_the_ticket(self):
        lab = _Lab()
        ticket = self.assigned(lab, entities=[TicketEntity(kind="node", ref="12")])
        [turn] = lab.runs.started
        assert (turn["agent_id"], turn["by"], turn["rounds"], turn["trigger"]) == (1, "Alice", 15, "ticket")
        assert "# Ticket #1: Node 12 flaps" in turn["task"] and "Since 09:00." in turn["task"]
        assert "Concerns: node 12" in turn["task"] and "finish_ticket" in turn["task"]
        assert lab.tickets.work.ticket_of(turn["id"]) == ticket.id
        assert lab.tickets.get(ticket.id, ALICE).status == TicketStatus.in_progress

    def test_an_agent_whose_identity_may_not_write_tickets_is_refused(self):
        lab = _Lab()
        with pytest.raises(TicketRefused, match="tickets.write"):
            reader = Assignee(kind=AssigneeKind.agent, ref="Läsaren")
            lab.tickets.create(TicketCreate(title="x", assignee=reader), ALICE)
        ticket, _ = lab.tickets.create(TicketCreate(title="y"), ALICE)
        with pytest.raises(TicketRefused, match="no enabled AI agent"):
            lab.tickets.update(ticket.id, TicketUpdate(assignee=Assignee(kind=AssigneeKind.agent, ref="Sover")), ALICE)
        assert lab.runs.started == []

    def test_the_agent_asks_and_an_answer_wakes_it_with_what_is_new(self):
        lab = _Lab()
        ticket = self.assigned(lab)
        first = lab.runs.started[0]["id"]
        finish = TicketFinish(outcome=TicketOutcome.waiting, comment="1. Which uplink?")
        assert lab.tickets.finish(ticket.id, finish, GRABBEN).status == TicketStatus.waiting
        with pytest.raises(TicketRefused, match="finished already"):
            lab.tickets.finish(ticket.id, finish, GRABBEN)
        lab.runs.end(first, summary="1. Which uplink?")
        assert len(lab.runs.started) == 1
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="The one to r2"), ALICE)
        second = lab.runs.started[1]["task"]
        assert second.index("1. Which uplink?") < second.index("### New since your last turn") < second.index("r2")
        comment = [e for e in lab.tickets.events(ticket.id, ALICE) if e.text and "Which uplink" in e.text][0]
        assert f"[task #{first}](/operations/agent-tasks/{first})" in comment.text

    def test_what_happens_during_a_turn_waits_for_it_to_end(self):
        lab = _Lab()
        ticket = self.assigned(lab)
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="Also r3"), ALICE)
        assert len(lab.runs.started) == 1
        lab.tickets.finish(ticket.id, TicketFinish(outcome=TicketOutcome.waiting, comment="Looking"), GRABBEN)
        lab.runs.end(lab.runs.started[0]["id"])
        assert len(lab.runs.started) == 2

    def test_a_turn_that_ends_without_finishing_leaves_the_ticket_waiting(self):
        lab = _Lab()
        ticket = self.assigned(lab)
        lab.runs.end(lab.runs.started[0]["id"], error="It ran out of time.")
        after = lab.tickets.get(ticket.id, ALICE)
        last = lab.tickets.events(ticket.id, ALICE)[-2]
        assert after.status == TicketStatus.waiting and last.author.name == "ACE-X"
        assert "without finishing its turn: It ran out of time." in last.text
        assert len(lab.runs.started) == 1

    def test_turns_without_a_person_are_bounded(self):
        lab = _Lab(agent_max_turns=1)
        report = TicketReport(title="BGP down", fingerprint="f", source="alertmanager", assignee=self.GRABBEN)
        ticket, _ = lab.tickets.report(report, ALERTS)
        lab.tickets.finish(ticket.id, TicketFinish(outcome=TicketOutcome.waiting, comment="Flapping?"), GRABBEN)
        lab.runs.end(lab.runs.started[0]["id"])
        lab.tickets.report(report, ALERTS)
        assert len(lab.runs.started) == 1
        assert "1 turns on it in a row without a person" in lab.tickets.events(ticket.id, ALICE)[-1].text
        lab.tickets.comment(ticket.id, TicketCommentCreate(text="Yes, look again"), ALICE)
        assert len(lab.runs.started) == 2

    def test_a_ticket_handed_over_to_a_person_is_theirs(self):
        lab = _Lab()
        ticket = self.assigned(lab)
        bob = Assignee(kind=AssigneeKind.person, ref="bob@acme.se")
        finish = TicketFinish(outcome=TicketOutcome.handed_over, comment="Needs hands on site", assignee=bob)
        after = lab.tickets.finish(ticket.id, finish, GRABBEN)
        assert after.assignee == bob and after.status == TicketStatus.open
        lab.runs.end(lab.runs.started[0]["id"])
        assert len(lab.runs.started) == 1

    def test_a_ticket_handed_over_to_another_agent_is_its_turn_next(self):
        lab = _Lab()
        ticket = self.assigned(lab)
        tosen = Assignee(kind=AssigneeKind.agent, ref="Tösen")
        finish = TicketFinish(outcome=TicketOutcome.handed_over, comment="For Tösen", assignee=tosen)
        lab.tickets.finish(ticket.id, finish, GRABBEN)
        lab.runs.end(lab.runs.started[0]["id"])
        assert [turn["agent_id"] for turn in lab.runs.started] == [1, 4]

    def test_only_the_agent_it_is_assigned_to_finishes_a_turn(self):
        lab = _Lab()
        ticket = self.assigned(lab)
        with pytest.raises(TicketRefused, match="Only an AI agent"):
            lab.tickets.finish(ticket.id, TicketFinish(outcome=TicketOutcome.resolved, comment="Done"), ALICE)


class _Behind(LocalTicketProvider):
    """A system behind that tells what changed: each poll answers the next of `answers`, or nothing new."""

    capabilities = TicketCapabilities(comments=True, internal_comments=True, assignment=True, changes=True)

    def __init__(self, db):
        super().__init__(db)
        self.answers: list[TicketChanges] = []
        self.asked: list = []
        #: What another process does while this one asks.
        self.meanwhile = None

    def changes(self, cursor):
        self.asked.append(cursor)
        if self.meanwhile is not None:
            self.meanwhile()
        return self.answers.pop(0) if self.answers else TicketChanges(cursor=cursor or "c0")


class TestWhatChangesBehind:
    BOB_ACTOR = Actor(kind=ActorKind.person, name="Bob", email="bob@acme.se", ref="bob")

    def lab(self):
        lab = _Lab()
        lab.behind = _Behind(lab.db)
        lab.tickets.provider = lab.behind
        lab.feed = TicketFeed(lab.tickets, TicketSettings())
        return lab

    def made_behind(self, lab, **fields):
        """A ticket made in the system behind, not through ACE-X."""
        return lab.behind.create(TicketCreate(title="Made in Fuji", **fields), self.BOB_ACTOR)

    def event(self, kind, author=None, **fields):
        author = author or self.BOB_ACTOR
        return TicketEvent(id="e", kind=kind, at="2027-01-02T10:00:00Z", author=author, **fields)

    def test_the_first_poll_starts_from_now(self):
        lab = self.lab()
        assert lab.feed.enabled and lab.feed.poll() == 0
        lab.feed.poll()
        assert lab.behind.asked == [None, "c0"]

    def test_what_others_did_is_told_and_what_acex_did_is_not_told_again(self):
        lab = self.lab()
        lab.destination("noc")
        ticket = self.made_behind(lab)
        events = [
            self.event(TicketEventKind.created),
            self.event(TicketEventKind.comment, text="Seen it", through_acex=True),
            self.event(TicketEventKind.comment, text="On site at 14"),
        ]
        lab.behind.answers = [TicketChanges(tickets=[ticket], events={ticket.id: events}, cursor="c1")]
        assert lab.feed.poll() == 2
        assert lab.summaries() == ["**Bob** made the ticket.", "**Bob** added a comment:"]
        assert lab.tickets.get(ticket.id, CAROL).audience == TicketAudience.organization

    def test_a_ticket_given_to_an_agent_behind_is_its_turn(self):
        lab = self.lab()
        ticket = self.made_behind(lab, assignee=Assignee(kind=AssigneeKind.agent, ref="Grabben"))
        event = self.event(TicketEventKind.assignment, new="Grabben")
        lab.behind.answers = [TicketChanges(tickets=[ticket], events={ticket.id: [event]}, cursor="c1")]
        lab.feed.poll()
        [turn] = lab.runs.started
        assert (turn["agent_id"], turn["by"]) == (1, "Bob") and "Made in Fuji" in turn["task"]

    def test_only_the_process_that_moves_the_cursor_acts(self):
        lab = self.lab()
        lab.destination("noc")
        lab.feed.poll()
        ticket = self.made_behind(lab)
        lab.behind.answers = [
            TicketChanges(tickets=[ticket], events={ticket.id: [self.event(TicketEventKind.created)]}, cursor="c1")
        ]
        lab.behind.meanwhile = lambda: lab.feed.advance("c0", "c-other")
        assert lab.feed.poll() == 0 and lab.notifications.sent == []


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
        report = TicketReport(
            title="BGP down on r1", fingerprint="alert-123", source="alertmanager", audience=TicketAudience.organization
        )
        first, new = lab.tickets.report(report, ALERTS)
        again, new_again = lab.tickets.report(report, ALERTS)
        assert new and not new_again and again.id == first.id
        assert [e.kind.value for e in lab.tickets.events(first.id, ALICE)] == ["created", "comment"]
        assert first.source == "alertmanager"

    def test_once_its_ticket_is_resolved_the_same_report_makes_another(self):
        lab = _Lab()
        report = TicketReport(
            title="BGP down on r1", fingerprint="alert-123", source="alertmanager", audience=TicketAudience.organization
        )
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
        bob = Assignee(kind=AssigneeKind.person, ref="bob@acme.se")
        ticket, _ = lab.tickets.create(
            TicketCreate(title="Uplink down", priority=TicketPriority.high, assignee=bob), ALICE
        )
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
        provider = client.get("/api/v1/tickets/provider").json()
        assert provider["name"] == "local"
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
