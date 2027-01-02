"""The tickets of the installation, through its one ticket provider.

Everything that makes or acts on tickets comes through here: people in the web interface, machines that report what
they saw (an alert source, a routine), and AI agents. The provider keeps the tickets; ACE-X keeps beside them only its
own: the nodes and sites each concerns, and the fingerprint that makes a report the same as an earlier one, so a
report that comes again while its ticket is open is added to it instead of making another.
"""

import builtins
from contextlib import contextmanager

from acex.models.ticket import TicketLink, TicketLinkEntity
from acex.tickets.notifications import TicketNotifier
from acex_devkit.tickets import (
    Actor,
    ActorKind,
    Assignee,
    AssigneeKind,
    Ticket,
    TicketCommentCreate,
    TicketCreate,
    TicketEntity,
    TicketEvent,
    TicketPage,
    TicketProvider,
    TicketProviderInfo,
    TicketRefused,
    TicketReport,
    TicketUpdate,
    TicketView,
    TicketVisibility,
)
from sqlmodel import col, select


class TicketManager:
    #: The prefix of the user name Keycloak gives the service account of a client.
    SERVICE_ACCOUNT = "service-account-"

    def __init__(self, db, provider: TicketProvider, notifier: TicketNotifier, agents=None):
        """`agents` is the AIAgentManager, to know an agent by its client and offer agents as assignees."""
        self.db = db
        self.provider = provider
        self.notifier = notifier
        self.agents = agents

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Who acts
    # ------------------------------------------------------------------

    def actor(self, claims: dict) -> Actor:
        """Who the caller is, from their verified token: a person with their name, verified e-mail and groups, an AI
        agent by its client, or another machine."""
        username = claims.get("preferred_username") or claims.get("sub") or "anonymous"
        client = claims.get("client_id") or (
            username.removeprefix(self.SERVICE_ACCOUNT) if username.startswith(self.SERVICE_ACCOUNT) else None
        )
        if client:
            agent = self.agent_named_by(client)
            kind = ActorKind.agent if agent else ActorKind.system
            return Actor(kind=kind, name=agent or client, ref=client)
        email = claims.get("email") if claims.get("email_verified", False) else None
        groups = [group.lstrip("/") for group in claims.get("groups") or [] if isinstance(group, str)]
        return Actor(
            kind=ActorKind.person, name=claims.get("name") or username, email=email, ref=username, groups=groups
        )

    def agent_named_by(self, client_id: str) -> str | None:
        if self.agents is None:
            return None
        return next((agent.name for agent in self.agents.list() if agent.client_id == client_id), None)

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def info(self) -> TicketProviderInfo:
        return TicketProviderInfo(
            name=self.provider.name, label=self.provider.label, capabilities=self.provider.capabilities
        )

    def list(self, view: TicketView, claims: dict, limit: int = 50, cursor: str | None = None) -> TicketPage:
        page = self.provider.list_view(view, self.actor(claims), limit, cursor)
        return TicketPage(items=self.with_entities(page.items), next_cursor=page.next_cursor)

    def get(self, id: str, claims: dict) -> Ticket:
        return self.with_entities([self.provider.get(id, self.actor(claims))])[0]

    def events(self, id: str, claims: dict) -> builtins.list[TicketEvent]:
        return self.provider.events(id, self.actor(claims))

    def assignees(self, query: str, claims: dict) -> builtins.list[Assignee]:
        """Whom a ticket can be given to: the provider's people and groups, and the AI agents of ACE-X."""
        found = self.provider.assignees(query, self.actor(claims))
        if self.agents is not None:
            text = query.strip().lower()
            found += [
                Assignee(kind=AssigneeKind.agent, ref=agent.name)
                for agent in self.agents.list()
                if agent.enabled and text in agent.name.lower()
            ]
        return found

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    def create(self, payload: TicketCreate, claims: dict) -> tuple[Ticket, bool]:
        """Make a ticket as the caller. Returns it and whether it is new: False when its fingerprint names a ticket
        that is still open, which the report was added to."""
        return self.open(payload, self.actor(claims), None)

    def report(self, payload: TicketReport, claims: dict) -> tuple[Ticket, bool]:
        """As `create`, for a machine reporting what it saw: `source` says which."""
        return self.open(payload, self.actor(claims), payload.source)

    def update(self, id: str, changes: TicketUpdate, claims: dict) -> Ticket:
        actor = self.actor(claims)
        if "assignee" in changes.model_fields_set and not self.provider.capabilities.assignment:
            raise TicketRefused(f"{self.provider.label} tickets cannot be assigned from ACE-X.")
        before = self.provider.get(id, actor)
        after = self.with_entities([self.provider.update(id, changes, actor)])[0]
        link = self.link(after.id)
        if after.status != before.status:
            self.notifier.notify("status", after, link, actor, old=before.status.value, new=after.status.value)
        if after.assignee != before.assignee:
            self.notifier.notify(
                "assigned",
                after,
                link,
                actor,
                new=after.assignee.name or after.assignee.ref if after.assignee else None,
            )
        return after

    def comment(self, id: str, comment: TicketCommentCreate, claims: dict) -> TicketEvent:
        actor = self.actor(claims)
        capabilities = self.provider.capabilities
        if not capabilities.comments:
            raise TicketRefused(f"{self.provider.label} tickets cannot be commented from ACE-X.")
        if comment.visibility == TicketVisibility.internal and not capabilities.internal_comments:
            raise TicketRefused(f"{self.provider.label} has no internal comments.")
        event = self.provider.comment(id, comment, actor)
        ticket = self.with_entities([self.provider.get(id, actor)])[0]
        self.notifier.notify(
            "commented", ticket, self.link(id), actor, text=comment.text, visibility=comment.visibility
        )
        return event

    def open(self, payload: TicketCreate, actor: Actor, source: str | None) -> tuple[Ticket, bool]:
        existing = self.open_with(payload.fingerprint, actor) if payload.fingerprint else None
        if existing is not None:
            text = f"Reported again: **{payload.title}**\n\n{payload.description}".strip()
            self.provider.comment(existing.id, TicketCommentCreate(text=text), actor)
            link = self.link(existing.id, entities=payload.entities)
            ticket = self.with_entities([existing])[0]
            self.notifier.notify("repeated", ticket, link, actor, text=text)
            return ticket, False
        ticket = self.provider.create(payload, actor, source)
        link = self.link(ticket.id, fingerprint=payload.fingerprint, source=source, entities=payload.entities)
        ticket = self.with_entities([ticket])[0]
        self.notifier.notify("created", ticket, link, actor)
        return ticket, True

    def open_with(self, fingerprint: str, actor: Actor) -> Ticket | None:
        """The ticket made for `fingerprint` the latest, while it is open."""
        with self.session() as session:
            link = session.exec(
                select(TicketLink)
                .where(TicketLink.provider == self.provider.name, TicketLink.fingerprint == fingerprint)
                .order_by(col(TicketLink.id).desc())
            ).first()
        if link is None:
            return None
        tickets = self.provider.get_many([link.external_id], actor)
        return tickets[0] if tickets and tickets[0].status.is_open else None

    # ------------------------------------------------------------------
    # What ACE-X keeps beside the tickets
    # ------------------------------------------------------------------

    def link(self, external_id: str, **keep) -> int:
        """The id of ACE-X's record of the ticket, made the first time; `keep` may set its fingerprint and source,
        and add the entities it concerns."""
        with self.session() as session:
            link = session.exec(
                select(TicketLink).where(
                    TicketLink.provider == self.provider.name, TicketLink.external_id == external_id
                )
            ).first()
            if link is None:
                link = TicketLink(provider=self.provider.name, external_id=external_id)
            for field in ("fingerprint", "source"):
                if keep.get(field):
                    setattr(link, field, keep[field])
            session.add(link)
            session.flush()
            known = {
                (row.kind, row.ref)
                for row in session.exec(select(TicketLinkEntity).where(TicketLinkEntity.link_id == link.id))
            }
            for entity in keep.get("entities") or []:
                if (entity.kind, entity.ref) not in known:
                    session.add(TicketLinkEntity(link_id=link.id, kind=entity.kind, ref=entity.ref))
                    known.add((entity.kind, entity.ref))
            session.commit()
            return link.id

    def with_entities(self, tickets: builtins.list[Ticket]) -> builtins.list[Ticket]:
        """The tickets, each with the nodes and sites ACE-X keeps for it."""
        if not tickets:
            return tickets
        with self.session() as session:
            rows = session.exec(
                select(TicketLink.external_id, TicketLinkEntity.kind, TicketLinkEntity.ref)
                .join(TicketLinkEntity, TicketLinkEntity.link_id == TicketLink.id)
                .where(TicketLink.provider == self.provider.name)
                .where(col(TicketLink.external_id).in_([ticket.id for ticket in tickets]))
            ).all()
        entities: dict[str, builtins.list[TicketEntity]] = {}
        for external_id, kind, ref in rows:
            entities.setdefault(external_id, []).append(TicketEntity(kind=kind, ref=ref))
        return [ticket.model_copy(update={"entities": entities.get(ticket.id, [])}) for ticket in tickets]

    def tickets_of(self, kind: str, ref: str, claims: dict) -> builtins.list[Ticket]:
        """The tickets ACE-X knows to concern a node or a site, as the caller may see them."""
        with self.session() as session:
            ids = session.exec(
                select(TicketLink.external_id)
                .join(TicketLinkEntity, TicketLinkEntity.link_id == TicketLink.id)
                .where(
                    TicketLink.provider == self.provider.name,
                    TicketLinkEntity.kind == kind,
                    TicketLinkEntity.ref == ref,
                )
            ).all()
        return self.with_entities(self.provider.get_many(list(ids), self.actor(claims)))


__all__ = ["TicketManager"]
