from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, model_validator

from acex_devkit.models.base import PersistedResponse
from acex_devkit.models.pagination import PaginatedResponse


class JobState(StrEnum):
    #: Waiting for its `run_at`; then it is queued, or run by the backend itself.
    scheduled = "scheduled"
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"
    #: A workflow run in evaluate mode, waiting to be continued after a step.
    paused = "paused"


class JobFailure(StrEnum):
    """Why a job failed, when the UI explains the reason."""

    #: The device rejected the login: the credentials are not enough to get in.
    authentication_failed = "authentication_failed"
    #: The login works, but the account cannot reach the privilege level the work needs.
    privilege_failed = "privilege_failed"


class JobSubjectType(StrEnum):
    """The kind of object a job is about, for finding every job that concerns it."""

    node = "node"
    logical_node = "logical_node"
    asset = "asset"
    workflow = "workflow"


class JobBase(BaseModel):
    #: The job type, e.g. "acex.ztp.discover". Also the Celery task name.
    type: str
    #: The job this one runs under: a batch, or a step of a workflow run, which in turn runs under the run.
    parent_id: int | None = None
    #: Derived from the job type and its data, never set by the caller.
    subject_type: JobSubjectType | None = None
    subject_id: int | None = None
    #: Typed per job type, and only ids: workers fetch the rest from the API.
    data: dict | None = None
    #: Typed per job type; set when a worker reports success.
    result: dict | None = None
    state: JobState = JobState.queued
    attempts: int = 0
    error: str | None = None
    #: Set with `error` when it is one of JobFailure's.
    error_category: JobFailure | None = None
    #: The user's username (`sub` when the token has none), or "system" for jobs the backend creates itself.
    created_by: str
    claimed_by: str | None = None
    #: The `sub` of whoever cancelled the job.
    cancelled_by: str | None = None
    created_at: datetime
    #: When a scheduled job is due.
    run_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobResponse(PersistedResponse, JobBase):
    #: On a batch's parent: how many of its jobs are in each state. The
    #: parent's own state is derived from these.
    children: dict[JobState, int] | None = None


class JobSummary(PersistedResponse):
    """A job in a listing. Its data, result and error are fetched one job at a time."""

    type: str
    state: JobState
    parent_id: int | None = None
    subject_type: JobSubjectType | None = None
    subject_id: int | None = None
    attempts: int
    #: Who started the job, as in `JobBase.created_by`.
    created_by: str
    claimed_by: str | None = None
    created_at: datetime
    run_at: datetime | None = None
    finished_at: datetime | None = None
    children: dict[JobState, int] | None = None


class JobPage(PaginatedResponse[JobSummary]):
    """A page of the job list, and whether it could have listed the jobs of everyone."""

    #: False for a caller who holds `operations.jobs` but not `operations.jobs.all`: the page lists the jobs they
    #: started, whatever they ask for, and a switch between all jobs and their own has nothing to switch.
    sees_all: bool = True


class JobPurge(BaseModel):
    """How many jobs a purge deleted, batch parents included."""

    deleted: int


class JobUpdate(BaseModel):
    """What a worker reports on a job it runs: that it has claimed it, or how it ended."""

    #: running claims the job; succeeded and failed finish it.
    state: Literal[JobState.running, JobState.succeeded, JobState.failed]
    #: With succeeded, for job types that give a result. With failed, for one that reports what it did before it failed.
    result: dict | None = None
    #: With failed: why.
    error: str | None = None
    #: With failed: the kind of failure, when it is one of JobFailure's.
    error_category: JobFailure | None = None

    @model_validator(mode="after")
    def _fits_state(self) -> "JobUpdate":
        if self.result is not None and self.state not in (JobState.succeeded, JobState.failed):
            raise ValueError("a result is only reported with state succeeded or failed")
        if self.state == JobState.failed and not self.error:
            raise ValueError("state failed needs an error")
        if self.error is not None and self.state != JobState.failed:
            raise ValueError("an error is only reported with state failed")
        if self.error_category is not None and self.state != JobState.failed:
            raise ValueError("an error category is only reported with state failed")
        return self
