"""What happens to tickets in the system behind, learned by asking it what changed since the last time.

ACE-X reads tickets live, so it needs to learn of changes made in the system behind only to act on them as it does on
changes made through it: notify the destinations, and let an agent the ticket is assigned to take a turn. It keeps
nothing of the tickets but the provider's cursor. What it made itself comes back marked `through_acex`, and is not
acted on twice. A provider that cannot tell what changed (`capabilities.changes`) is read as always, without this.
"""

import asyncio
import logging
from contextlib import contextmanager

from acex.models.notification import Moments
from acex.models.ticket import TicketCursor
from acex.settings.sections import TicketSettings
from acex_devkit.tickets import Actor, ActorKind, Ticket, TicketAudience, TicketEvent, TicketEventKind
from sqlalchemy.exc import IntegrityError
from sqlmodel import update

logger = logging.getLogger("acex.tickets")


class TicketFeed:
    #: Whom ACE-X asks the system behind as.
    SYSTEM = Actor(kind=ActorKind.system, name="ACE-X", ref="acex")
    #: The happening a destination hears of, by what the event is.
    HAPPENINGS = {
        TicketEventKind.created: "created",
        TicketEventKind.comment: "commented",
        TicketEventKind.status: "status",
        TicketEventKind.assignment: "assigned",
    }

    def __init__(self, tickets, settings: TicketSettings):
        """`tickets` is the TicketManager."""
        self.tickets = tickets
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

    @property
    def enabled(self) -> bool:
        return self.provider.capabilities.changes

    async def run(self) -> None:
        """Ask now, then every `changes_seconds`. Started with the API when the provider can tell."""
        while True:
            try:
                await asyncio.to_thread(self.poll)
            except Exception:
                logger.exception(f"[Tickets] asking {self.provider.label} what changed failed")
            await asyncio.sleep(self.settings.changes_seconds)

    def poll(self) -> int:
        """Learn what changed since the cursor and act on it; how many events were acted on. Of processes that ask
        at once, the one that moves the cursor on acts, and the others let it."""
        cursor = self.cursor()
        changes = self.provider.changes(cursor)
        if not self.advance(cursor, changes.cursor):
            return 0
        acted = 0
        for ticket in changes.tickets:
            events = [event for event in changes.events.get(ticket.id, []) if not event.through_acex]
            if events:
                self.happened(ticket, events)
                acted += len(events)
        return acted

    def happened(self, ticket: Ticket, events: list[TicketEvent]) -> None:
        """Act on what others did to the ticket in the system behind: tell the destinations of each, then let the
        agent it is assigned to, if any, take a turn on all of it. A ticket ACE-X learns of this way is the
        organization's, as a ticket made through ACE-X is unless its maker says."""
        link = self.tickets.link(ticket.id, new_audience=TicketAudience.organization)
        ticket = self.tickets.known([ticket], self.SYSTEM)[0]
        for event in events:
            happening = self.HAPPENINGS.get(event.kind)
            if happening is not None:
                self.tickets.notifier.notify(happening, ticket, link, event.author, **self.about(event))
        self.tickets.wake(ticket, link, events[-1].author)

    def cursor(self) -> str | None:
        with self.session() as session:
            row = session.get(TicketCursor, self.provider.name)
            return row.cursor if row is not None else None

    def advance(self, old: str | None, new: str) -> bool:
        """Move the cursor from `old` to `new`; False when another process moved it first."""
        with self.session() as session:
            if old is None:
                session.add(TicketCursor(provider=self.provider.name, cursor=new))
                try:
                    session.commit()
                except IntegrityError:
                    return False
                return True
            moved = session.exec(
                update(TicketCursor)
                .where(TicketCursor.provider == self.provider.name, TicketCursor.cursor == old)
                .values(cursor=new, updated_at=Moments.now())
            )
            session.commit()
            return moved.rowcount == 1

    @staticmethod
    def about(event: TicketEvent) -> dict:
        """What the notification of the event says besides the ticket."""
        if event.kind == TicketEventKind.comment:
            return {"text": event.text or "", "visibility": event.visibility}
        if event.kind == TicketEventKind.status:
            return {"old": event.old, "new": event.new}
        if event.kind == TicketEventKind.assignment:
            return {"new": event.new}
        return {}


__all__ = ["TicketFeed"]
