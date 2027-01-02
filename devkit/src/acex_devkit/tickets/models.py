"""The tickets of ACE-X as every ticket provider speaks them, whatever system keeps them: ACE-X itself (`local`), or
one behind an adapter such as Fuji, Azure DevOps or an ITSM. A provider maps its own statuses, priorities and people
onto these and back."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field, model_validator


class TicketStatus(StrEnum):
    """What a ticket's status means, whatever the system behind calls it (kept as `native_status`)."""

    open = "open"
    in_progress = "in_progress"
    #: Waiting for someone else: the one who asked, a supplier, a change window.
    waiting = "waiting"
    resolved = "resolved"
    closed = "closed"

    @property
    def is_open(self) -> bool:
        return self not in (TicketStatus.resolved, TicketStatus.closed)


class TicketPriority(StrEnum):
    low = "low"
    normal = "normal"
    high = "high"
    critical = "critical"

    @property
    def rank(self) -> int:
        return list(TicketPriority).index(self)


class ActorKind(StrEnum):
    person = "person"
    #: An AI agent of ACE-X, acting as its own client.
    agent = "agent"
    #: A machine that is not an agent: an alert source, a routine, ACE-X itself.
    system = "system"


class Actor(BaseModel):
    """Who does something to a ticket. ACE-X takes it from the caller's verified token, never from what the caller
    sends, so a provider may write it as the requester or the author even when it logs in as a system account."""

    kind: ActorKind
    name: str
    #: A person's e-mail, only when the identity provider has verified it.
    email: str | None = None
    #: The user name of a person, or the client id of an agent or a machine.
    ref: str | None = None
    #: The groups of a person, from their token: what "assigned to my groups" means to a provider that has none of its
    #: own. Not kept with what the actor did.
    groups: list[str] = Field(default=[], exclude=True)


class AssigneeKind(StrEnum):
    person = "person"
    group = "group"
    agent = "agent"


class Assignee(BaseModel):
    kind: AssigneeKind
    #: A person's e-mail, a group's name or an agent's name, or the provider's own id of them.
    ref: str = Field(min_length=1, max_length=320)
    #: How to show them; the ref when not given.
    name: str | None = None


class TicketEntity(BaseModel):
    """A node or site of ACE-X a ticket concerns. ACE-X keeps these itself, whatever the provider."""

    kind: str = Field(pattern=r"^(node|site)$")
    ref: str = Field(min_length=1, max_length=200)


class TicketAudience(StrEnum):
    """Who sees a ticket in ACE-X besides the one who asked and whom it is assigned to, who always do. ACE-X keeps it,
    whatever the provider."""

    #: No one else.
    private = "private"
    #: Everyone who may read tickets.
    organization = "organization"


class TicketRelation(BaseModel):
    """How the caller stands to a ticket: filled by ACE-X."""

    #: They asked for it.
    requester: bool = False
    #: It is assigned to them, to one of their groups or, for an agent, to the agent.
    assignee: bool = False


class Ticket(BaseModel):
    #: The provider's id of it, as it shows it: "42", "FUJI-1234".
    id: str
    title: str
    #: Markdown.
    description: str = ""
    status: TicketStatus
    #: The status as the system behind calls it, when it has its own.
    native_status: str | None = None
    priority: TicketPriority = TicketPriority.normal
    requester: Actor
    assignee: Assignee | None = None
    created_at: datetime
    updated_at: datetime
    #: The ticket's page in the system behind, for anything ACE-X does not show; None for `local`.
    url: str | None = None
    #: What made it, when a machine did: "alertmanager", "routine", ...
    source: str | None = None
    #: The nodes and sites it concerns: filled by ACE-X, not by the provider.
    entities: list[TicketEntity] = []
    #: Who else sees it: filled by ACE-X.
    audience: TicketAudience = TicketAudience.private
    #: How the caller stands to it: filled by ACE-X.
    you: TicketRelation = TicketRelation()

    def relation(self, actor: Actor) -> TicketRelation:
        """How `actor` stands to the ticket: the requester by their verified e-mail, or by their user name or client
        when they have none; the assignee as the person, a member of the group, or the agent."""
        if actor.email:
            requester = actor.email == self.requester.email
        else:
            requester = bool(actor.ref) and actor.ref == self.requester.ref
        assignee = self.assignee
        if assignee is None:
            assigned = False
        elif assignee.kind == AssigneeKind.group:
            assigned = assignee.ref in actor.groups
        elif assignee.kind == AssigneeKind.agent:
            assigned = actor.kind == ActorKind.agent and assignee.ref == actor.name
        else:
            assigned = assignee.ref in (actor.email, actor.ref)
        return TicketRelation(requester=requester, assignee=assigned)

    @property
    def visible(self) -> bool:
        """Whether the caller (`you`) sees it: they asked for it, it is assigned to them, or it is the
        organization's."""
        return self.audience == TicketAudience.organization or self.you.requester or self.you.assignee


class TicketCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=50_000)
    priority: TicketPriority = TicketPriority.normal
    assignee: Assignee | None = None
    entities: list[TicketEntity] = []
    #: What makes a report the same as an earlier one, e.g. an alert's fingerprint: while the ticket made for it is
    #: open, the same fingerprint adds a comment to it instead of making another.
    fingerprint: str | None = Field(None, min_length=1, max_length=200)
    #: Who else sees it. Kept by ACE-X, not the provider.
    audience: TicketAudience = TicketAudience.organization


class TicketReport(TicketCreate):
    """A ticket a machine reports: what it saw, and what made it."""

    #: The source: "alertmanager", "routine", ... Shown on the ticket and in its notifications.
    source: str = Field(min_length=1, max_length=64)


class TicketUpdate(BaseModel):
    """The fields sent change; an `assignee` sent as null unassigns."""

    title: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=50_000)
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assignee: Assignee | None = None
    #: Kept by ACE-X, not the provider: only the one who asked and whom it is assigned to change it.
    audience: TicketAudience | None = None


class TicketOutcome(StrEnum):
    """How an AI agent leaves a ticket at the end of its turn on it."""

    #: It asked for what it needs, and waits for the answer.
    waiting = "waiting"
    resolved = "resolved"
    #: It gave the ticket to a person, a group or another agent.
    handed_over = "handed_over"


class TicketFinish(BaseModel):
    """The end of an AI agent's turn on a ticket assigned to it: one comment, and where the ticket goes."""

    outcome: TicketOutcome
    #: What it saw, what it concludes, and the next step or its questions. Kept short on purpose.
    comment: str = Field(min_length=1, max_length=3000)
    #: Whom it is handed over to: needed for `handed_over`, and only for it.
    assignee: Assignee | None = None

    @model_validator(mode="after")
    def check_assignee(self) -> "TicketFinish":
        if (self.outcome == TicketOutcome.handed_over) != (self.assignee is not None):
            raise ValueError("An assignee is given when the ticket is handed over, and only then.")
        return self


class TicketVisibility(StrEnum):
    public = "public"
    #: For whom the ticket is assigned to only, never for the one who asked, e.g. a customer.
    internal = "internal"


class TicketCommentCreate(BaseModel):
    text: str = Field(min_length=1, max_length=50_000)
    visibility: TicketVisibility = TicketVisibility.public


class TicketEventKind(StrEnum):
    created = "created"
    comment = "comment"
    status = "status"
    priority = "priority"
    assignment = "assignment"
    #: The title or the description changed.
    edited = "edited"


class TicketEvent(BaseModel):
    """One thing that happened to a ticket, in its timeline."""

    id: str
    kind: TicketEventKind
    at: datetime
    author: Actor
    visibility: TicketVisibility = TicketVisibility.public
    #: A comment's text.
    text: str | None = None
    #: What a status, priority or assignment changed from and to, as shown.
    old: str | None = None
    new: str | None = None
    #: Made through the account ACE-X logs in with, so ACE-X acted on it when it made it: a provider sets it from who
    #: the system says made the change, and ACE-X does not act on it again when it learns of it (`changes`).
    through_acex: bool = False


class TicketView(StrEnum):
    """The lists ACE-X shows. A provider answers each as the caller's view: to a provider behind a system account,
    "mine" is what it can match the actor to. Of `open` and `all`, ACE-X shows the caller only the tickets they see
    (`Ticket.visible`)."""

    #: Open, and assigned to me or to one of my groups.
    assigned = "assigned"
    #: Open, and asked for by me.
    requested = "requested"
    #: Open.
    open = "open"
    #: Every ticket the provider shows ACE-X, the latest changed first.
    all = "all"


class TicketPage(BaseModel):
    items: list[Ticket]
    #: Give it back for the next page; None on the last.
    next_cursor: str | None = None


class TicketCapabilities(BaseModel):
    """What a provider can do beyond reading and creating, so ACE-X offers only that."""

    comments: bool = True
    internal_comments: bool = False
    assignment: bool = True
    #: It lists whom a ticket can be assigned to.
    assignees: bool = False
    #: It tells ACE-X what changed since a cursor (`changes`), so ACE-X learns of changes made in the system behind.
    changes: bool = False


class TicketProviderInfo(BaseModel):
    """The installation's ticket provider, as the frontend needs it."""

    name: str
    label: str
    capabilities: TicketCapabilities


class TicketChanges(BaseModel):
    """What changed in the system behind since a cursor: the tickets, as they are now, and what happened to each."""

    tickets: list[Ticket] = []
    #: What happened to each ticket since the cursor, the oldest first, by the ticket's id.
    events: dict[str, list[TicketEvent]] = {}
    #: Where to go on from next time: the provider's own, which ACE-X keeps and gives back as it is.
    cursor: str


__all__ = [
    "Actor",
    "ActorKind",
    "Assignee",
    "AssigneeKind",
    "Ticket",
    "TicketAudience",
    "TicketCapabilities",
    "TicketChanges",
    "TicketCommentCreate",
    "TicketCreate",
    "TicketEntity",
    "TicketEvent",
    "TicketEventKind",
    "TicketFinish",
    "TicketOutcome",
    "TicketPage",
    "TicketPriority",
    "TicketProviderInfo",
    "TicketRelation",
    "TicketReport",
    "TicketStatus",
    "TicketUpdate",
    "TicketView",
    "TicketVisibility",
]
