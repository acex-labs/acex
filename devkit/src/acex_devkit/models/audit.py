"""The audit log: who did what. An entry is written for the actions chosen to be audited, in the same transaction as
the action itself, and is never changed or removed by the API."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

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


class AuditList(PaginatedResponse[AuditEventResponse]):
    """A page of the audit log, the latest first."""
