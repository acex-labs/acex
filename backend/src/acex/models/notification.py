"""Notification destinations and the deliveries of messages to them."""

from datetime import UTC, datetime

from acex.models.authorship import Authored
from acex_devkit.models.notification import DeliveryState
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlmodel import Field, SQLModel


class Moments:
    @staticmethod
    def now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def column(nullable: bool = True) -> Column:
        return Column(DateTime(timezone=True), nullable=nullable)

    @staticmethod
    def aware(value: datetime | None) -> datetime | None:
        """A time read back from a database that keeps no zone (SQLite), as the UTC it was written in."""
        return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


class NotificationDestination(SQLModel, Authored, table=True):
    """Somewhere ACE-X sends messages. Its URL, and a webhook's signing key, are a `webhook` credential it owns."""

    __tablename__ = "notification_destination"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    #: A `DestinationKind`.
    kind: str
    description: str = ""
    enabled: bool = True
    #: Not a foreign key, as for an AI agent's: the destination owns it and deletes it with itself.
    credential_id: int | None = None
    #: The host of its URL, to tell destinations apart without the URL, which is a secret.
    host: str | None = None
    #: Whether a webhook's messages are signed.
    signed: bool = False


class NotificationDelivery(SQLModel, table=True):
    """One message to one destination, as written for it, and how sending it went."""

    __tablename__ = "notification_delivery"
    __table_args__ = (Index("ix_notification_delivery_source", "source_kind", "source_id"),)

    id: int | None = Field(default=None, primary_key=True)
    destination_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("notification_destination.id", ondelete="SET NULL"), nullable=True, index=True
        ),
    )
    destination_name: str
    destination_kind: str
    #: What the message is about: `ai_run`, `test`, ...
    source_kind: str
    source_id: int | None = None
    #: A `DeliveryState`. A plain string, so a new state needs no migration.
    state: str = Field(default=DeliveryState.queued, sa_column=Column(String, nullable=False, index=True))
    attempts: int = 0
    status_code: int | None = None
    error: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    #: The message as the destination takes it, serialized: sent again as it is on a later try.
    body: str = Field(sa_column=Column(Text, nullable=False))
    #: The job of its last try.
    job_id: int | None = Field(
        default=None, sa_column=Column(Integer, ForeignKey("job.id", ondelete="SET NULL"), nullable=True)
    )
    created_at: datetime = Field(default_factory=Moments.now, sa_column=Moments.column(False))
    sent_at: datetime | None = Field(default=None, sa_column=Moments.column())


__all__ = ["NotificationDelivery", "NotificationDestination"]
