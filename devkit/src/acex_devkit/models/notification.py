"""Notifications: destinations ACE-X sends messages to, such as a Teams or Slack channel or any webhook, and each
delivery of a message to one of them.

Destinations belong to the whole of ACE-X; a source, such as the report of an AI agent's task, names which of them a
message goes to. The backend writes the message for each kind of destination; a worker only sends it, from the queue
of notifications, so that sending needs nothing but a way out to the destination.
"""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from acex_devkit.models.base import AuthoredResponse, PersistedResponse


class DestinationKind(StrEnum):
    #: A Teams channel, through a Workflows webhook ("Post to a channel when a webhook request is received").
    teams = "teams"
    #: A Slack channel, through an incoming webhook of a Slack app.
    slack = "slack"
    #: Any HTTP endpoint, sent the message as JSON and, with a secret, signed with HMAC-SHA256.
    webhook = "webhook"


class DestinationBase(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: DestinationKind
    description: str = ""
    enabled: bool = True


class DestinationSecrets(BaseModel):
    """What only the destination's credential holds. Sent, never returned."""

    #: Where messages are posted. It carries the right to post, so it is kept as a secret.
    url: str | None = None
    #: For a `webhook`: the key its messages are signed with, in the X-ACEX-Signature header.
    secret: str | None = None

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL")
        return value


class DestinationCreate(DestinationBase, DestinationSecrets):
    url: str


class DestinationUpdate(DestinationSecrets):
    """The fields sent change; send `url` or `secret` only to replace them, and `secret` as "" to stop signing."""

    name: str | None = Field(None, min_length=1, max_length=64)
    description: str | None = None
    enabled: bool | None = None


class DestinationResponse(PersistedResponse, DestinationBase, AuthoredResponse):
    #: The host the messages go to, to tell destinations apart; the URL itself is never returned.
    host: str | None = None
    #: Whether its messages are signed.
    signed: bool = False


class DeliveryState(StrEnum):
    #: Waiting for a worker to send it, or for its next try.
    queued = "queued"
    sent = "sent"
    #: Given up: refused by the destination, or every try failed.
    failed = "failed"


class DeliveryResponse(BaseModel):
    """One message to one destination."""

    id: int
    #: None once the destination is deleted; its name stays.
    destination_id: int | None = None
    destination_name: str
    destination_kind: DestinationKind
    #: What the message is about, e.g. `ai_run` and the run's id, or `test`.
    source_kind: str
    source_id: int | None = None
    state: DeliveryState
    attempts: int = 0
    #: The destination's answer to the last try, when it gave one.
    status_code: int | None = None
    error: str | None = None
    created_at: datetime
    sent_at: datetime | None = None


class NotificationFact(BaseModel):
    label: str
    value: str


class NotificationItem(BaseModel):
    """One thing a message lists, such as a finding of a report."""

    title: str
    severity: str | None = None
    detail: str | None = None
    #: The nodes it concerns, by hostname.
    nodes: list[str] = []
    #: What a person could do about it.
    action: str | None = None


class Notification(BaseModel):
    """What a message says, before it is written for a kind of destination."""

    title: str
    #: ok, info, warning or critical; the colour of the message.
    severity: str | None = None
    #: Markdown.
    summary: str = ""
    facts: list[NotificationFact] = []
    items: list[NotificationItem] = []
    #: Where to read more in ACE-X.
    link: str | None = None
    link_text: str = "Open in ACE-X"


# ── What a worker and the backend tell each other ───────────────────


class WebhookJob(BaseModel):
    """The data of a delivery's job. Only the delivery's id: its URL is a secret, and a job's data is shown in Jobs."""

    delivery_id: int


class WebhookRequest(BaseModel):
    """What a worker sends for a delivery: a POST of `body` to `url` with `headers`."""

    url: str
    headers: dict[str, str] = {}
    body: str


class WebhookResult(BaseModel):
    """What the destination answered. Any answer is a result: the backend decides from the status code whether the
    message went through, is to be tried again, or was refused."""

    status_code: int
    #: The start of the answer's body, to show why it was refused.
    detail: str | None = None


__all__ = [
    "DeliveryResponse",
    "DeliveryState",
    "DestinationBase",
    "DestinationCreate",
    "DestinationKind",
    "DestinationResponse",
    "DestinationSecrets",
    "DestinationUpdate",
    "Notification",
    "NotificationFact",
    "NotificationItem",
    "WebhookJob",
    "WebhookRequest",
    "WebhookResult",
]
