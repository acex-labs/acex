"""AI agents working the tickets assigned to them, a turn at a time.

Assigning a ticket to an agent starts a task: one turn, in which the agent reads the ticket and its timeline, asks for
what it needs or finds out, and ends with `finish_ticket`: waiting for an answer, resolved, or handed over. Whenever
someone else acts on the ticket while it is still the agent's, another turn follows, one at a time. The ticket is the
agent's memory: each turn is given all of it, with what is new since the last one marked.

A turn that ends without finishing leaves the ticket waiting, with why; so does a run of turns without a person
acting, or an agent that cannot take the ticket. What an agent may do in a turn is its identity's to decide: it acts
with its own token, and it takes tickets only when the identity provider lets it write them.
"""

import asyncio
import builtins
from contextlib import contextmanager
from functools import partial

from acex.ai_agents.runs import AIRunConflict, AIRunInvalid, AIRuns, AIRunUnavailable
from acex.models.ai_run import AIRun
from acex.models.ticket import TicketLink, TicketRun
from acex.settings.sections import TicketSettings
from acex_devkit.models.ai_run import LIVE_RUN_STATES
from acex_devkit.tickets import (
    Actor,
    ActorKind,
    Assignee,
    AssigneeKind,
    Ticket,
    TicketCommentCreate,
    TicketEvent,
    TicketEventKind,
    TicketFinish,
    TicketOutcome,
    TicketRefused,
    TicketStatus,
    TicketUpdate,
    TicketVisibility,
)
from sqlmodel import col, select


class TicketWork:
    #: Who writes what ACE-X itself says on a ticket.
    SYSTEM = Actor(kind=ActorKind.system, name="ACE-X", ref="acex")
    #: Where a task is shown in the web interface.
    TASK_PAGE = "/operations/agent-tasks"
    #: How a finished turn leaves the ticket.
    STATUSES = {TicketOutcome.waiting: TicketStatus.waiting, TicketOutcome.resolved: TicketStatus.resolved}

    def __init__(self, tickets, runs: AIRuns, settings: TicketSettings):
        """`tickets` is the TicketManager."""
        self.tickets = tickets
        self.runs = runs
        self.settings = settings

    @contextmanager
    def session(self):
        session = next(self.tickets.db.get_session())
        try:
            yield session
        finally:
            session.close()

    @property
    def provider(self):
        return self.tickets.provider

    # ------------------------------------------------------------------
    # Whether an agent takes a ticket
    # ------------------------------------------------------------------

    def check(self, assignee: Assignee | None) -> None:
        """Refuse to give a ticket to an agent that cannot work it: one that is not there or is disabled, cannot log
        in, or whose identity may not write tickets."""
        if assignee is None or assignee.kind != AssigneeKind.agent:
            return
        agent = self.agent_named(assignee.ref)
        if agent is None:
            raise TicketRefused(f"There is no enabled AI agent named {assignee.ref!r}.")
        verification = asyncio.run(self.tickets.agents.verify(agent.id))
        if not verification.ok:
            raise TicketRefused(f"The AI agent {agent.name!r} cannot log in: {verification.error}")
        if "tickets.write" not in verification.permissions:
            raise TicketRefused(
                f"The AI agent {agent.name!r} may not work tickets: its identity does not hold tickets.write."
            )

    def agent_named(self, name: str):
        return next((a for a in self.tickets.agents.list() if a.name == name and a.enabled), None)

    # ------------------------------------------------------------------
    # Turns
    # ------------------------------------------------------------------

    def wake(self, ticket: Ticket, link_id: int, actor: Actor) -> None:
        """After `actor` acted on the ticket: when it is an open ticket of an agent and the actor is someone else,
        the agent takes a turn on it, or another after the one it is taking."""
        assignee = ticket.assignee
        if assignee is None or assignee.kind != AssigneeKind.agent or not ticket.status.is_open:
            return
        if actor.kind == ActorKind.agent and actor.name == assignee.ref:
            return
        with self.session() as session:
            turn = self.live_turn(session, link_id)
            if turn is not None:
                turn.pending_by = actor.kind.value
                session.add(turn)
                session.commit()
                return
        self.start(ticket, link_id, actor.kind, actor.name)

    def start(self, ticket: Ticket, link_id: int, woken_by: ActorKind, started_by: str) -> None:
        agent = self.agent_named(ticket.assignee.ref)
        if agent is None:
            self.halt(ticket, link_id, f"There is no enabled AI agent named {ticket.assignee.ref!r} to work it.")
            return
        turns = self.turns_without_a_person(link_id)
        if woken_by != ActorKind.person and turns >= self.settings.agent_max_turns:
            self.halt(
                ticket,
                link_id,
                f"AI agents have taken {turns} turns on it in a row without a person: it waits for one to act.",
            )
            return
        actor = Actor(kind=ActorKind.agent, name=agent.name, ref=agent.client_id)
        ticket = self.tickets.known([ticket], actor)[0]
        task = TicketTask(ticket, self.provider.events(ticket.id, actor), agent.name).text()
        try:
            self.runs.start(
                agent.id,
                task,
                started_by,
                max_rounds=self.settings.agent_max_rounds,
                made=partial(self.keep_turn, link_id, agent.name, woken_by),
                trigger="ticket",
            )
        except (AIRunUnavailable, AIRunConflict, AIRunInvalid) as exc:
            self.halt(ticket, link_id, f"{agent.name} could not take a turn on it: {exc}")
            return
        if ticket.status != TicketStatus.in_progress:
            self.provider.update(ticket.id, TicketUpdate(status=TicketStatus.in_progress), actor)

    def ended(self, run_id: int) -> None:
        """Listens for ended runs: a turn that did not finish leaves the ticket waiting, with why; one that someone
        acted during is followed by another."""
        with self.session() as session:
            turn = session.exec(select(TicketRun).where(TicketRun.run_id == run_id)).first()
            if turn is None:
                return
            link = session.get(TicketLink, turn.link_id)
            run = session.get(AIRun, run_id)
            if link is None or link.provider != self.provider.name:
                return
            external_id, link_id = link.external_id, link.id
            outcome, pending_by, agent_name = turn.outcome, turn.pending_by, turn.agent_name
            summary, error = (run.summary, run.error) if run is not None else (None, None)
        ticket = self.provider.get(external_id, self.SYSTEM)
        if outcome is None and self.theirs(ticket, agent_name):
            text = f"{agent_name} ended {self.task_link(run_id)} without finishing its turn"
            text += f": {error}" if error else "."
            if summary:
                text += f"\n\n{summary}"
            ticket = self.halt(ticket, link_id, text)
        if pending_by is not None and self.theirs(ticket):
            self.start(ticket, link_id, ActorKind(pending_by), self.SYSTEM.name)

    def finish(self, id: str, payload: TicketFinish, actor: Actor) -> Ticket:
        """An agent's end of its turn: its one comment, and the ticket waiting, resolved or handed over."""
        if actor.kind != ActorKind.agent:
            raise TicketRefused("Only an AI agent finishes a turn on a ticket.")
        ticket = self.tickets.seen(id, actor)
        if not ticket.you.assignee:
            raise TicketRefused(f"Ticket {id} is not assigned to {actor.name}.")
        link_id = self.tickets.link(ticket.id)
        with self.session() as session:
            turn = self.live_turn(session, link_id)
            if turn is None or turn.agent_name != actor.name or turn.outcome is not None:
                raise TicketRefused(f"{actor.name} has no turn on ticket {id} to finish: it is finished already.")
            run_id = turn.run_id
        if payload.outcome == TicketOutcome.handed_over:
            self.check(payload.assignee)
            changes = TicketUpdate(assignee=payload.assignee, status=TicketStatus.open)
        else:
            changes = TicketUpdate(status=self.STATUSES[payload.outcome])
        text = f"{payload.comment}\n\n— {self.task_link(run_id)}"
        self.provider.comment(ticket.id, TicketCommentCreate(text=text), actor)
        after = self.tickets.known([self.provider.update(ticket.id, changes, actor)], actor)[0]
        with self.session() as session:
            turn = session.exec(select(TicketRun).where(TicketRun.run_id == run_id)).one()
            turn.outcome = payload.outcome.value
            session.add(turn)
            session.commit()
        notifier = self.tickets.notifier
        notifier.notify("commented", after, link_id, actor, text=text)
        if after.status != ticket.status:
            notifier.notify("status", after, link_id, actor, old=ticket.status.value, new=after.status.value)
        if after.assignee != ticket.assignee:
            notifier.notify("assigned", after, link_id, actor, new=after.assignee.name or after.assignee.ref)
        self.wake(after, link_id, actor)
        return after

    def ticket_of(self, run_id: int) -> str | None:
        """The ticket a run is a turn on, if any."""
        with self.session() as session:
            row = session.exec(
                select(TicketLink.external_id)
                .join(TicketRun, TicketRun.link_id == TicketLink.id)
                .where(TicketRun.run_id == run_id)
            ).first()
        return row

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def halt(self, ticket: Ticket, link_id: int, text: str) -> Ticket:
        """Say why on the ticket, and leave it waiting for a person."""
        self.provider.comment(ticket.id, TicketCommentCreate(text=text), self.SYSTEM)
        self.tickets.notifier.notify("commented", ticket, link_id, self.SYSTEM, text=text)
        if ticket.status == TicketStatus.waiting:
            return ticket
        after = self.provider.update(ticket.id, TicketUpdate(status=TicketStatus.waiting), self.SYSTEM)
        self.tickets.notifier.notify(
            "status", after, link_id, self.SYSTEM, old=ticket.status.value, new=TicketStatus.waiting.value
        )
        return after

    def keep_turn(self, link_id: int, agent_name: str, woken_by: ActorKind, run_id: int) -> None:
        with self.session() as session:
            session.add(TicketRun(link_id=link_id, run_id=run_id, agent_name=agent_name, woken_by=woken_by.value))
            session.commit()

    def turns_without_a_person(self, link_id: int) -> int:
        """How many of the ticket's latest turns were woken by someone other than a person, in a row."""
        with self.session() as session:
            woken = session.exec(
                select(TicketRun.woken_by).where(TicketRun.link_id == link_id).order_by(col(TicketRun.id).desc())
            ).all()
        turns = 0
        for kind in woken:
            if kind == ActorKind.person.value:
                break
            turns += 1
        return turns

    @staticmethod
    def live_turn(session, link_id: int) -> TicketRun | None:
        """The turn an agent is taking on the ticket now, if any."""
        return session.exec(
            select(TicketRun)
            .join(AIRun, col(AIRun.id) == TicketRun.run_id)
            .where(TicketRun.link_id == link_id, col(AIRun.state).in_(LIVE_RUN_STATES))
            .order_by(col(TicketRun.id).desc())
        ).first()

    @staticmethod
    def theirs(ticket: Ticket, agent_name: str | None = None) -> bool:
        """Whether the ticket is open and an agent's: the one named, or any."""
        assignee = ticket.assignee
        return (
            assignee is not None
            and assignee.kind == AssigneeKind.agent
            and agent_name in (None, assignee.ref)
            and ticket.status.is_open
        )

    @classmethod
    def task_link(cls, run_id: int) -> str:
        return f"[task #{run_id}]({cls.TASK_PAGE}/{run_id})"


class TicketTask:
    """What an agent is given for a turn on a ticket: how to work it, and the ticket with its whole timeline."""

    #: How an agent works a ticket. The organization tunes it with skills, not by changing this.
    HOW = """\
You are assigned ticket #{id} in ACE-X. This task is one turn of your work on it. You remember nothing of earlier
turns: the ticket and its timeline below are all there is, and what is new since your last turn is marked.

How to work it:

1. Understand first. What is asked, by whom, and what has the timeline answered already? If you lack what you need
   to do the right thing, ask for it: all your questions in one comment, numbered and concrete, and leave the ticket
   waiting. Do not start investigating broadly, and do not ask again what is answered.
2. Gather only what you need. Read what concerns the ticket's nodes and sites and the question asked, and stop when
   you can answer. Change nothing on devices unless the ticket asks for it.
3. Finish with `finish_ticket`, once: `waiting` when you asked something, `resolved` when it is done, or
   `handed_over` to a person, a group or another agent when it needs them, saying why. Keep the comment short: what
   you saw, with where you saw it; what you conclude; the next step or your questions. Tell what you know from what
   you assume, and say so when you do not know. Do not repeat the ticket, and write nothing for filler."""

    #: Comes before what happened after the agent last acted on the ticket.
    NEW = "### New since your last turn"

    def __init__(self, ticket: Ticket, events: builtins.list[TicketEvent], agent_name: str):
        self.ticket = ticket
        self.events = events
        self.agent_name = agent_name

    def text(self) -> str:
        t = self.ticket
        lines = [self.HOW.format(id=t.id), "", f"# Ticket #{t.id}: {t.title}", ""]
        lines.append(f"- Status: {t.status.value}, priority: {t.priority.value}")
        lines.append(f"- Asked by: {self.who(t.requester)}, {t.created_at:%Y-%m-%d %H:%M} UTC")
        if t.source:
            lines.append(f"- Made by: {t.source}")
        if t.entities:
            lines.append("- Concerns: " + ", ".join(f"{e.kind} {e.ref}" for e in t.entities))
        lines += ["", "## Description", "", t.description or "(none)", "", "## Timeline", ""]
        new = self.new_from()
        for index, event in enumerate(self.events):
            if index == new:
                lines += [self.NEW, ""]
            lines.append(self.line(event))
        if new == len(self.events):
            lines += [self.NEW, "", "(nothing)"]
        return "\n".join(lines)

    def new_from(self) -> int | None:
        """Where what happened after the agent last acted begins; None when it never has."""
        mine = [
            index
            for index, event in enumerate(self.events)
            if event.author.kind == ActorKind.agent and event.author.name == self.agent_name
        ]
        return mine[-1] + 1 if mine else None

    @classmethod
    def line(cls, event: TicketEvent) -> str:
        head = f"- {event.at:%Y-%m-%d %H:%M} {cls.who(event.author)}"
        if event.kind == TicketEventKind.comment:
            internal = " (internal)" if event.visibility == TicketVisibility.internal else ""
            return f"{head} commented{internal}:\n\n{cls.quoted(event.text or '')}\n"
        if event.kind == TicketEventKind.created:
            return f"{head} made the ticket"
        if event.kind == TicketEventKind.edited:
            return f"{head} changed the title or description"
        return f"{head} changed the {event.kind.value} from {event.old or 'nothing'} to {event.new or 'nothing'}"

    @staticmethod
    def who(actor: Actor) -> str:
        if actor.kind == ActorKind.person:
            return f"{actor.name} <{actor.email}>" if actor.email else actor.name
        return f"{actor.name} ({actor.kind.value})"

    @staticmethod
    def quoted(text: str) -> str:
        return "\n".join(f"  > {line}" for line in text.splitlines())


__all__ = ["TicketTask", "TicketWork"]
