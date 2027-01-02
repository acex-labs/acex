"""The `local` ticket provider: ACE-X keeps the tickets itself, in its own database."""

import builtins
from contextlib import contextmanager
from datetime import UTC, datetime

from acex.models.notification import Moments
from acex.models.ticket import LocalTicket, LocalTicketEvent
from acex_devkit.tickets import (
    Actor,
    Assignee,
    AssigneeKind,
    Ticket,
    TicketCapabilities,
    TicketCommentCreate,
    TicketCreate,
    TicketEvent,
    TicketEventKind,
    TicketNotFound,
    TicketPage,
    TicketProvider,
    TicketStatus,
    TicketUpdate,
    TicketView,
)
from sqlmodel import col, or_, select


class LocalTicketProvider(TicketProvider):
    name = "local"
    label = "ACE-X"
    capabilities = TicketCapabilities(comments=True, internal_comments=True, assignment=True, assignees=True)

    #: The statuses of a ticket that is still to be worked.
    OPEN = [status.value for status in TicketStatus if status.is_open]

    def __init__(self, db, settings=None):
        super().__init__(settings)
        self.db = db

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    def get(self, id: str, actor: Actor) -> Ticket:
        with self.session() as session:
            return self.ticket(self.row(session, id))

    def get_many(self, ids: builtins.list[str], actor: Actor) -> builtins.list[Ticket]:
        numbers = [int(id) for id in ids if id.isdigit()]
        if not numbers:
            return []
        with self.session() as session:
            return [
                self.ticket(row) for row in session.exec(select(LocalTicket).where(col(LocalTicket.id).in_(numbers)))
            ]

    def list_view(self, view: TicketView, actor: Actor, limit: int = 50, cursor: str | None = None) -> TicketPage:
        offset = int(cursor) if cursor and cursor.isdigit() else 0
        query = select(LocalTicket)
        if view != TicketView.all:
            query = query.where(col(LocalTicket.status).in_(self.OPEN))
        if view == TicketView.assigned:
            query = query.where(self.assigned_to(actor))
        elif view == TicketView.requested:
            query = query.where(self.requested_by(actor))
        query = query.order_by(col(LocalTicket.updated_at).desc(), col(LocalTicket.id).desc())
        with self.session() as session:
            rows = session.exec(query.offset(offset).limit(limit + 1)).all()
        more = len(rows) > limit
        return TicketPage(
            items=[self.ticket(row) for row in rows[:limit]], next_cursor=str(offset + limit) if more else None
        )

    def create(self, payload: TicketCreate, actor: Actor, source: str | None = None) -> Ticket:
        with self.session() as session:
            row = LocalTicket(
                title=payload.title,
                description=payload.description,
                priority=payload.priority.value,
                requester_kind=actor.kind.value,
                requester_name=actor.name,
                requester_email=actor.email,
                requester_ref=actor.ref,
                source=source,
                **self.assignee_columns(payload.assignee),
            )
            session.add(row)
            session.flush()
            session.add(self.event(row.id, TicketEventKind.created, actor))
            session.commit()
            session.refresh(row)
            return self.ticket(row)

    def update(self, id: str, changes: TicketUpdate, actor: Actor) -> Ticket:
        sent = changes.model_fields_set
        with self.session() as session:
            row = self.row(session, id)
            if ("title" in sent and changes.title and changes.title != row.title) or (
                "description" in sent and changes.description is not None and changes.description != row.description
            ):
                row.title = changes.title or row.title
                row.description = row.description if changes.description is None else changes.description
                session.add(self.event(row.id, TicketEventKind.edited, actor))
            for field in ("status", "priority"):
                value = getattr(changes, field)
                if field in sent and value is not None and value.value != getattr(row, field):
                    session.add(
                        self.event(row.id, TicketEventKind(field), actor, old=getattr(row, field), new=value.value)
                    )
                    setattr(row, field, value.value)
            if "assignee" in sent and self.assignee(row) != changes.assignee:
                old = self.shown(self.assignee(row))
                for key, value in self.assignee_columns(changes.assignee).items():
                    setattr(row, key, value)
                session.add(
                    self.event(row.id, TicketEventKind.assignment, actor, old=old, new=self.shown(changes.assignee))
                )
            row.updated_at = datetime.now(UTC)
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.ticket(row)

    def comment(self, id: str, comment: TicketCommentCreate, actor: Actor) -> TicketEvent:
        with self.session() as session:
            row = self.row(session, id)
            event = self.event(row.id, TicketEventKind.comment, actor, text=comment.text)
            event.visibility = comment.visibility.value
            row.updated_at = datetime.now(UTC)
            session.add_all([event, row])
            session.commit()
            session.refresh(event)
            return self.event_of(event)

    def events(self, id: str, actor: Actor) -> builtins.list[TicketEvent]:
        with self.session() as session:
            row = self.row(session, id)
            query = select(LocalTicketEvent).where(LocalTicketEvent.ticket_id == row.id).order_by(LocalTicketEvent.id)
            return [self.event_of(event) for event in session.exec(query)]

    def assignees(self, query: str, actor: Actor) -> builtins.list[Assignee]:
        """The actor's groups, and the people tickets were asked by or given to, that match `query`."""
        text = query.strip().lower()
        found = [Assignee(kind=AssigneeKind.group, ref=group) for group in actor.groups if text in group.lower()]
        with self.session() as session:
            emails = set(
                session.exec(select(LocalTicket.requester_email).where(col(LocalTicket.requester_email).is_not(None)))
            )
            people = select(LocalTicket.assignee_ref).where(LocalTicket.assignee_kind == AssigneeKind.person.value)
            emails |= set(session.exec(people))
        found += [
            Assignee(kind=AssigneeKind.person, ref=email) for email in sorted(emails) if email and text in email.lower()
        ]
        return found[:20]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def assigned_to(actor: Actor):
        mine = [LocalTicket.assignee_ref == ref for ref in (actor.email, actor.ref) if ref]
        if actor.kind.value == "agent":
            mine.append(
                (LocalTicket.assignee_kind == AssigneeKind.agent.value) & (LocalTicket.assignee_ref == actor.name)
            )
        if actor.groups:
            mine.append(
                (LocalTicket.assignee_kind == AssigneeKind.group.value)
                & col(LocalTicket.assignee_ref).in_(actor.groups)
            )
        return or_(*mine) if mine else col(LocalTicket.id).is_(None)

    @staticmethod
    def requested_by(actor: Actor):
        if actor.email:
            return LocalTicket.requester_email == actor.email
        return LocalTicket.requester_ref == actor.ref if actor.ref else col(LocalTicket.id).is_(None)

    @staticmethod
    def row(session, id: str) -> LocalTicket:
        row = session.get(LocalTicket, int(id)) if id.isdigit() else None
        if row is None:
            raise TicketNotFound(f"No ticket {id}.")
        return row

    @staticmethod
    def event(ticket_id: int, kind: TicketEventKind, actor: Actor, **values) -> LocalTicketEvent:
        old, new, text = values.get("old"), values.get("new"), values.get("text")
        return LocalTicketEvent(
            ticket_id=ticket_id,
            kind=kind.value,
            author_kind=actor.kind.value,
            author_name=actor.name,
            author_email=actor.email,
            author_ref=actor.ref,
            text=text,
            old_value=old,
            new_value=new,
        )

    @staticmethod
    def assignee_columns(assignee: Assignee | None) -> dict:
        if assignee is None:
            return {"assignee_kind": None, "assignee_ref": None, "assignee_name": None}
        return {"assignee_kind": assignee.kind.value, "assignee_ref": assignee.ref, "assignee_name": assignee.name}

    @staticmethod
    def assignee(row: LocalTicket) -> Assignee | None:
        if row.assignee_kind is None or row.assignee_ref is None:
            return None
        return Assignee(kind=row.assignee_kind, ref=row.assignee_ref, name=row.assignee_name)

    @staticmethod
    def shown(assignee: Assignee | None) -> str | None:
        return None if assignee is None else assignee.name or assignee.ref

    @classmethod
    def ticket(cls, row: LocalTicket) -> Ticket:
        return Ticket(
            id=str(row.id),
            title=row.title,
            description=row.description,
            status=row.status,
            priority=row.priority,
            requester=Actor(
                kind=row.requester_kind, name=row.requester_name, email=row.requester_email, ref=row.requester_ref
            ),
            assignee=cls.assignee(row),
            created_at=Moments.aware(row.created_at),
            updated_at=Moments.aware(row.updated_at),
            source=row.source,
        )

    @staticmethod
    def event_of(row: LocalTicketEvent) -> TicketEvent:
        return TicketEvent(
            id=str(row.id),
            kind=row.kind,
            at=Moments.aware(row.at),
            author=Actor(kind=row.author_kind, name=row.author_name, email=row.author_email, ref=row.author_ref),
            visibility=row.visibility,
            text=row.text,
            old=row.old_value,
            new=row.new_value,
        )


__all__ = ["LocalTicketProvider"]
