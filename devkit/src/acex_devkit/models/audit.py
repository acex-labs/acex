"""The audit log: who did what. An entry is written for the actions chosen to be audited, in the same transaction as
the action itself, and is never changed or removed by the API."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from acex_devkit.models.pagination import PaginatedResponse


class AuditEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: datetime
    #: A user name, or "system" for what ACEX did by itself.
    actor: str
    #: What was done, dotted: "job.started", "cve.state.set".
    action: str
    #: What it was done to: its kind, its ID, and its name when it was done, which stays readable if it is removed.
    subject_type: str | None = None
    subject_id: str | None = None
    subject_label: str | None = None
    summary: str
    #: The fields it changed, each as [before, after] in text.
    changes: dict[str, list[str | None]] = Field(default_factory=dict)
    #: Only for a recorded call to the API: the method, the route as declared, the ids in the path, the status it was
    #: answered with and the session it belongs to. `at` is the first of the calls it stands for and `last_at` the last.
    method: str | None = None
    route: str | None = None
    path_params: dict[str, str] | None = None
    status: int | None = None
    session_id: str | None = None
    last_at: datetime | None = None
    count: int | None = None
    #: The client it came through, as the token's `azp` names it: who acted for the actor, such as the AI assistant.
    client: str | None = None


class AuditList(PaginatedResponse[AuditEventResponse]):
    """A page of the audit log, the latest first."""


class AuditSessionEntry(BaseModel):
    """What happened in one session, without who it was: a call to the API, or a step of the click trail."""

    at: datetime
    kind: Literal["call", "page", "click", "error"] = "call"
    #: For a call, the route as declared; for a step of the trail, the page it was taken on.
    route: str
    #: What was clicked, or what the error said. None for a call and a page.
    label: str | None = None
    method: str | None = None
    path_params: dict[str, str] = Field(default_factory=dict)
    status: int | None = None
    last_at: datetime | None = None
    count: int = 1


class AuditSessionList(PaginatedResponse[AuditSessionEntry]):
    """The calls and the click trail of one session, the first first."""


class AuditTrailEvent(BaseModel):
    """A step in the web interface: a page that was opened, something that was clicked, or an error of the page."""

    kind: Literal["page", "click", "error"]
    #: The path of the page. A query or a fragment is cut off, since it can hold what someone typed.
    path: str = Field(min_length=1, max_length=500)
    label: str | None = Field(default=None, max_length=200)
    #: How long before the batch was sent it happened. The time is counted from the server's clock, so that the trail
    #: and the calls are in the same order whatever the clock of the browser says.
    age_ms: int = Field(default=0, ge=0, le=3_600_000)

    @field_validator("path")
    @classmethod
    def _without_query(cls, value: str) -> str:
        return value.split("?", 1)[0].split("#", 1)[0]


class AuditTrailBatch(BaseModel):
    events: list[AuditTrailEvent] = Field(min_length=1, max_length=100)


class AuditTrailSettings(BaseModel):
    """Whether the web interface should send its click trail."""

    enabled: bool


class AuditActiveUsers(BaseModel):
    #: The day, or the Monday the week starts with, in UTC.
    start: date
    users: int


class AuditPageViews(BaseModel):
    #: The path of the page, with the ids in it written `{id}`.
    page: str
    views: int


class AuditFunctionUse(BaseModel):
    method: str
    route: str
    count: int


class AuditUsage(BaseModel):
    """How much ACEX was used in a period, without who used it. Counted from page views and from calls that change or
    run something and succeeded; reads are not counted, since the web interface reads by itself."""

    since: datetime
    until: datetime
    #: What is recorded now, to tell an empty figure from one that cannot be had.
    changes: bool
    clicks: bool
    #: False when the installation records nothing about who: then there are no numbers of users.
    users_counted: bool
    users_per_day: list[AuditActiveUsers] = Field(default_factory=list)
    users_per_week: list[AuditActiveUsers] = Field(default_factory=list)
    pages: list[AuditPageViews] = Field(default_factory=list)
    functions: list[AuditFunctionUse] = Field(default_factory=list)


class AuditUsageAccess(BaseModel):
    """Whether the caller has usage statistics to look at."""

    available: bool
