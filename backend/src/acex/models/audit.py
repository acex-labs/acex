from datetime import UTC, datetime

from sqlalchemy import Column, ForeignKey, Index, Integer
from sqlmodel import Field, Relationship, SQLModel


def utcnow():
    return datetime.now(UTC)


class AuditEvent(SQLModel, table=True):
    """Who did what, and to what. Written with the action, never changed."""

    __tablename__ = "audit_event"
    __table_args__ = (Index("ix_audit_event_subject", "subject_type", "subject_id"),)

    id: int | None = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=utcnow, index=True)
    actor: str = Field(index=True)
    action: str = Field(index=True)
    subject_type: str | None = None
    subject_id: str | None = None
    subject_label: str | None = None
    summary: str
    method: str | None = Field(default=None, index=True)
    route: str | None = None
    path_params: str | None = None
    status: int | None = None
    #: Reads that are the same call (see acex.audit.requests) are one row: the first is `at`, the last is `last_at`.
    last_at: datetime | None = None
    count: int | None = None
    session_id: str | None = Field(default=None, index=True)
    #: The client it came through, as the token's `azp` names it: who acted for the actor, such as the AI assistant.
    client: str | None = Field(default=None, index=True)

    changes: list["AuditChange"] = Relationship(
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "lazy": "selectin"}
    )


class AuditChange(SQLModel, table=True):
    """A field an audited action changed, with its value before and after as text."""

    __tablename__ = "audit_change"

    event_id: int = Field(
        sa_column=Column(Integer, ForeignKey("audit_event.id", ondelete="CASCADE"), primary_key=True, nullable=False)
    )
    field: str = Field(primary_key=True)
    old_value: str | None = None
    new_value: str | None = None
