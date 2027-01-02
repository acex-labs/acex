"""The sessions that end in the session proxy, and the lines typed in them.

A session through the proxy is a row, so that it can be attached once, recorded and reviewed. A session that is only a
tunnel to the device is not: ACEX never sees it again after the certificate is handed over.
"""

from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlmodel import Field, SQLModel


def _moment(nullable: bool = True, **kwargs) -> Column:
    return Column(DateTime(timezone=True), nullable=nullable, **kwargs)


def _now() -> datetime:
    return datetime.now(UTC)


class SshSessionRow(SQLModel, table=True):
    """One session through the proxy. The id is the session id of the certificate: the proxy is told it by the broker
    and asks ACEX who the session belongs to."""

    __tablename__ = "ssh_session"
    __table_args__ = (Index("ix_ssh_session_actor_opened", "actor", "opened_at"),)

    id: str = Field(sa_column=Column(String(128), primary_key=True))
    #: The person who opened it.
    actor: str = Field(index=True)
    node_id: int = Field(index=True)
    hostname: str
    agent_id: str
    #: `ip:port` of the device, as the certificate holds it.
    target: str
    mode: str
    opened_at: datetime = Field(default_factory=_now, sa_column=_moment(False, index=True))
    expires_at: datetime = Field(sa_column=_moment(False))
    #: Set when the proxy took the session: once, never again.
    attached_at: datetime | None = Field(default=None, sa_column=_moment())
    closed_at: datetime | None = Field(default=None, sa_column=_moment())
    close_reason: str | None = Field(default=None, sa_column=Column(String(100), nullable=True))
    commands: int = 0


class SshSessionCommandRow(SQLModel, table=True):
    """A line a person typed in a session. Not an audit row: a session holds hundreds of them, and the audit log is one
    row per action."""

    __tablename__ = "ssh_session_command"

    session_id: str = Field(
        sa_column=Column(String(128), ForeignKey("ssh_session.id", ondelete="CASCADE"), primary_key=True)
    )
    seq: int = Field(sa_column=Column(Integer, primary_key=True, autoincrement=False))
    at: datetime = Field(sa_column=_moment(False))
    line: str = Field(sa_column=Column(Text, nullable=False))
