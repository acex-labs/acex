"""Tickets: the tables of the `local` provider, and what ACE-X keeps beside the tickets of any provider."""

from datetime import datetime

from acex.models.notification import Moments, NotificationDestination
from sqlalchemy import Column, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class LocalTicket(SQLModel, table=True):
    """A ticket of the `local` provider: ACE-X keeps it itself."""

    __tablename__ = "ticket"

    id: int | None = Field(default=None, primary_key=True)
    title: str
    description: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    #: A `TicketStatus`. Plain strings, so a new value needs no migration.
    status: str = Field(default="open", sa_column=Column(String, nullable=False, index=True))
    priority: str = "normal"
    requester_kind: str
    requester_name: str
    requester_email: str | None = Field(default=None, index=True)
    requester_ref: str | None = None
    assignee_kind: str | None = None
    assignee_ref: str | None = Field(default=None, index=True)
    assignee_name: str | None = None
    source: str | None = None
    created_at: datetime = Field(default_factory=Moments.now, sa_column=Moments.column(False))
    updated_at: datetime = Field(default_factory=Moments.now, sa_column=Moments.column(False))


class LocalTicketEvent(SQLModel, table=True):
    """One thing that happened to a ticket of the `local` provider."""

    __tablename__ = "ticket_event"

    id: int | None = Field(default=None, primary_key=True)
    ticket_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    #: A `TicketEventKind`.
    kind: str
    visibility: str = "public"
    author_kind: str
    author_name: str
    author_email: str | None = None
    author_ref: str | None = None
    text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    old_value: str | None = None
    new_value: str | None = None
    at: datetime = Field(default_factory=Moments.now, sa_column=Moments.column(False))


class TicketLink(SQLModel, table=True):
    """A ticket of the installation's provider that ACE-X has made or acted on, and what ACE-X keeps of its own about
    it: what made it, the fingerprint that makes a report the same as an earlier one, and who sees it. The ticket
    itself stays in the provider."""

    __tablename__ = "ticket_link"
    __table_args__ = (UniqueConstraint("provider", "external_id", name="uq_ticket_link_ticket"),)

    id: int | None = Field(default=None, primary_key=True)
    provider: str
    #: The provider's id of the ticket.
    external_id: str
    fingerprint: str | None = Field(default=None, index=True)
    source: str | None = None
    #: Who besides the one who asked and whom it is assigned to sees it: a TicketAudience.
    audience: str = "private"
    created_at: datetime = Field(default_factory=Moments.now, sa_column=Moments.column(False))


class TicketLinkEntity(SQLModel, table=True):
    """A node or site a ticket concerns."""

    __tablename__ = "ticket_link_entity"
    __table_args__ = (UniqueConstraint("link_id", "kind", "ref", name="uq_ticket_link_entity"),)

    id: int | None = Field(default=None, primary_key=True)
    link_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ticket_link.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    kind: str
    ref: str = Field(index=True)


class TicketRun(SQLModel, table=True):
    """A turn of an AI agent on a ticket assigned to it: the run that works it, what woke it, and how it left the
    ticket."""

    __tablename__ = "ticket_run"

    id: int | None = Field(default=None, primary_key=True)
    link_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ticket_link.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    run_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ai_run.id", ondelete="CASCADE"), nullable=False, unique=True)
    )
    agent_name: str
    #: The kind of actor whose action woke the agent (an ActorKind): a run of turns without a person is bounded.
    woken_by: str
    #: A TicketOutcome, once the agent finished its turn with one.
    outcome: str | None = None
    #: Someone else acted while the turn ran: another turn follows it. `pending_by` is their ActorKind.
    pending_by: str | None = None
    created_at: datetime = Field(default_factory=Moments.now, sa_column=Moments.column(False))


class TicketCursor(SQLModel, table=True):
    """How far ACE-X has learned what changed in a provider's system: the provider's own cursor."""

    __tablename__ = "ticket_cursor"

    provider: str = Field(primary_key=True)
    cursor: str = Field(sa_column=Column(Text, nullable=False))
    updated_at: datetime = Field(default_factory=Moments.now, sa_column=Moments.column(False))


class TicketNotificationRuleRecord(SQLModel, table=True):
    """What a notification destination hears of the tickets: one row per destination."""

    __tablename__ = "ticket_notification_rule"

    id: int | None = Field(default=None, primary_key=True)
    destination_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey(f"{NotificationDestination.__tablename__}.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        )
    )
    created: bool = True
    commented: bool = True
    status: bool = True
    assigned: bool = True
    repeated: bool = False
    internal: bool = False
    min_priority: str = "low"


__all__ = ["LocalTicket", "LocalTicketEvent", "TicketLink", "TicketLinkEntity", "TicketNotificationRuleRecord"]
