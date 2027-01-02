"""The tickets of the installation, through its one ticket provider.

Everything that makes or acts on tickets comes through here: people in the web interface, machines that report what
they saw (an alert source, a routine), and AI agents. The provider keeps the tickets; ACE-X keeps beside them only its
own: the nodes and sites each concerns, and the fingerprint that makes a report the same as an earlier one, so a
report that comes again while its ticket is open is added to it instead of making another, and who sees each.

A ticket is seen by the one who asked for it, by whom it is assigned to, and, when its audience is `organization`, by
everyone who may read tickets; to anyone else it is not there. Its internal comments are seen by whom it is assigned
to only.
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
    TicketAudience,
    TicketCommentCreate,
    TicketCreate,
    TicketEntity,
    TicketEvent,
    TicketFinish,
    TicketNotFound,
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
    #: How many of the provider's pages one list reads at most to fill a page of what the caller sees.
    PAGES = 10

    def __init__(self, db, provider: TicketProvider, notifier: TicketNotifier, agents=None):
        """`agents` is the AIAgentManager, to know an agent by its client and offer agents as assignees."""
        self.db = db
        self.provider = provider
        self.notifier = notifier
        self.agents = agents
        #: The AI agents' work on the tickets assigned to them (a TicketWork), once AI agents can run.
        self.work = None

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
        """A page of the view with the tickets the caller sees: as many of the provider's pages as it takes to fill
        it, up to PAGES, so a page may be short and still have a next."""
        actor = self.actor(claims)
        items: builtins.list[Ticket] = []
        for _ in range(self.PAGES):
            page = self.provider.list_view(view, actor, limit, cursor)
            items += self.seen_of(page.items, actor)
            cursor = page.next_cursor
            if len(items) >= limit or cursor is None:
                break
        return TicketPage(items=items, next_cursor=cursor)

    def get(self, id: str, claims: dict) -> Ticket:
        return self.seen(id, self.actor(claims))

    def events(self, id: str, claims: dict) -> builtins.list[TicketEvent]:
        """The timeline, without the internal comments unless the ticket is assigned to the caller."""
        actor = self.actor(claims)
        ticket = self.seen(id, actor)
        events = self.provider.events(id, actor)
        if ticket.you.assignee:
            return events
        return [event for event in events if event.visibility != TicketVisibility.internal]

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
        """Change what the caller sent, on a ticket they see. The audience is ACE-X's to keep: only the one who asked
        and whom it is assigned to change it."""
        actor = self.actor(claims)
        sent = changes.model_fields_set
        if "assignee" in sent and not self.provider.capabilities.assignment:
            raise TicketRefused(f"{self.provider.label} tickets cannot be assigned from ACE-X.")
        before = self.seen(id, actor)
        if "assignee" in sent and changes.assignee != before.assignee and self.work is not None:
            self.work.check(changes.assignee)
        audience = changes.audience if "audience" in sent else None
        if audience is not None and not (before.you.requester or before.you.assignee):
            raise TicketRefused("Only the one who asked and whom it is assigned to change who sees a ticket.")
        rest = sent - {"audience"}
        if rest:
            after = self.provider.update(id, TicketUpdate.model_validate(changes.model_dump(include=rest)), actor)
        else:
            after = self.provider.get(id, actor)
        link = self.link(after.id, audience=audience)
        after = self.known([after], actor)[0]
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
        self.wake(after, link, actor)
        return after

    def comment(self, id: str, comment: TicketCommentCreate, claims: dict) -> TicketEvent:
        actor = self.actor(claims)
        capabilities = self.provider.capabilities
        if not capabilities.comments:
            raise TicketRefused(f"{self.provider.label} tickets cannot be commented from ACE-X.")
        if comment.visibility == TicketVisibility.internal and not capabilities.internal_comments:
            raise TicketRefused(f"{self.provider.label} has no internal comments.")
        ticket = self.seen(id, actor)
        if comment.visibility == TicketVisibility.internal and not ticket.you.assignee:
            raise TicketRefused("Only whom a ticket is assigned to comment it internally.")
        event = self.provider.comment(id, comment, actor)
        link = self.link(id)
        self.notifier.notify("commented", ticket, link, actor, text=comment.text, visibility=comment.visibility)
        self.wake(ticket, link, actor)
        return event

    def finish(self, id: str, payload: TicketFinish, claims: dict) -> Ticket:
        """An AI agent's end of its turn on a ticket assigned to it (see TicketWork)."""
        if self.work is None:
            raise TicketRefused("AI agents cannot run here, so they work no tickets.")
        return self.work.finish(id, payload, self.actor(claims))

    def wake(self, ticket: Ticket, link_id: int, actor: Actor) -> None:
        """Let the agent the ticket is assigned to, if any, take a turn on what `actor` did."""
        if self.work is not None:
            self.work.wake(ticket, link_id, actor)

    def open(self, payload: TicketCreate, actor: Actor, source: str | None) -> tuple[Ticket, bool]:
        existing = self.open_with(payload.fingerprint, actor) if payload.fingerprint else None
        if existing is not None:
            text = f"Reported again: **{payload.title}**\n\n{payload.description}".strip()
            self.provider.comment(existing.id, TicketCommentCreate(text=text), actor)
            link = self.link(existing.id, entities=payload.entities)
            ticket = self.known([existing], actor)[0]
            self.notifier.notify("repeated", ticket, link, actor, text=text)
            self.wake(ticket, link, actor)
            return ticket, False
        if self.work is not None:
            self.work.check(payload.assignee)
        ticket = self.provider.create(payload, actor, source)
        link = self.link(
            ticket.id,
            fingerprint=payload.fingerprint,
            source=source,
            audience=payload.audience,
            entities=payload.entities,
        )
        ticket = self.known([ticket], actor)[0]
        self.notifier.notify("created", ticket, link, actor)
        self.wake(ticket, link, actor)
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
        """The id of ACE-X's record of the ticket, made the first time, then with `new_audience` if given; `keep` may
        set its fingerprint, source and audience, and add the entities it concerns."""
        with self.session() as session:
            link = session.exec(
                select(TicketLink).where(
                    TicketLink.provider == self.provider.name, TicketLink.external_id == external_id
                )
            ).first()
            if link is None:
                audience = keep.get("new_audience") or TicketAudience.private
                link = TicketLink(provider=self.provider.name, external_id=external_id, audience=audience)
            for field in ("fingerprint", "source", "audience"):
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

    def known(self, tickets: builtins.list[Ticket], actor: Actor) -> builtins.list[Ticket]:
        """The tickets, each with what ACE-X keeps for it, the nodes and sites it concerns and its audience, and how
        `actor` stands to it."""
        if not tickets:
            return tickets
        ids = [ticket.id for ticket in tickets]
        with self.session() as session:
            rows = session.exec(
                select(TicketLink.external_id, TicketLinkEntity.kind, TicketLinkEntity.ref)
                .join(TicketLinkEntity, TicketLinkEntity.link_id == TicketLink.id)
                .where(TicketLink.provider == self.provider.name)
                .where(col(TicketLink.external_id).in_(ids))
            ).all()
            audiences = dict(
                session.exec(
                    select(TicketLink.external_id, TicketLink.audience).where(
                        TicketLink.provider == self.provider.name, col(TicketLink.external_id).in_(ids)
                    )
                ).all()
            )
        entities: dict[str, builtins.list[TicketEntity]] = {}
        for external_id, kind, ref in rows:
            entities.setdefault(external_id, []).append(TicketEntity(kind=kind, ref=ref))
        return [
            ticket.model_copy(
                update={
                    "entities": entities.get(ticket.id, []),
                    "audience": TicketAudience(audiences.get(ticket.id, TicketAudience.private)),
                    "you": ticket.relation(actor),
                }
            )
            for ticket in tickets
        ]

    def seen_of(self, tickets: builtins.list[Ticket], actor: Actor) -> builtins.list[Ticket]:
        """Of the tickets, those `actor` sees, with what ACE-X keeps for them."""
        return [ticket for ticket in self.known(tickets, actor) if ticket.visible]

    def seen(self, id: str, actor: Actor) -> Ticket:
        """The ticket, when `actor` sees it; to anyone else it is not there."""
        found = self.seen_of([self.provider.get(id, actor)], actor)
        if not found:
            raise TicketNotFound(f"No ticket {id}.")
        return found[0]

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
        actor = self.actor(claims)
        return self.seen_of(self.provider.get_many(list(ids), actor), actor)


__all__ = ["TicketManager"]
