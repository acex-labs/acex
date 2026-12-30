"""Workers — `/workers/*`: how a worker finds its broker, and the jobs it runs."""

from __future__ import annotations

import json

from acex_devkit.models.ai_run import AgentEvents, AgentRound, AgentStep
from acex_devkit.models.job import JobFailure, JobResponse, JobState, JobSummary, JobUpdate
from acex_devkit.models.notification import WebhookRequest
from acex_devkit.models.worker import JobTypeInfo, WorkerConnection, WorkerConnectRequest
from pydantic import BaseModel

from acex_client.http import RestClient
from acex_client.resources.base import ActionMixin, ListMixin, Resource, action


class Jobs(Resource, ListMixin, ActionMixin):
    """Jobs — `/workers/jobs`. `query()` lists summaries; `get()` one job in full.

    A worker claims a job before running it, then reports how it ended. A
    claim or report that does not fit the job's state raises AcexConflictError.
    """

    path = "/workers/jobs"
    response_model = JobResponse  # type: ignore
    list_model = JobSummary  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    @action("GET", "{job_id}")
    def get(self, job_id: int) -> JobResponse: ...

    @action("PATCH", "{job_id}")
    def report(self, job_id: int, payload: JobUpdate) -> JobResponse: ...

    def claim(self, job_id: int) -> JobResponse:
        """Take the job. Its data comes back with it."""
        return self.report(job_id=job_id, payload=JobUpdate(state=JobState.running))

    def succeed(self, job_id: int, result: BaseModel | dict | None = None) -> JobResponse:
        if isinstance(result, BaseModel):
            result = result.model_dump(mode="json")
        return self.report(job_id=job_id, payload=JobUpdate(state=JobState.succeeded, result=result))

    def fail(self, job_id: int, error: str, error_category: JobFailure | None = None) -> JobResponse:
        payload = JobUpdate(state=JobState.failed, error=error, error_category=error_category)
        return self.report(job_id=job_id, payload=payload)


class AIRunSteps(Resource, ActionMixin):
    """The steps of AI agents' runs — `/workers/ai_runs`. A worker runs a step with what `step()` gives, asks the
    backend's model gateway for its round with `round()`, and writes the transcript with `events()`."""

    path = "/workers/ai_runs"
    #: Seconds a round may take: a reasoning model can think a long while before it answers.
    ROUND_TIMEOUT = 600.0

    @action("GET", "{run_id}/steps/{step}")
    def step(self, run_id: int, step: int) -> AgentStep:
        """What the step runs with, the agent's token among it. A run that is not at this step raises
        AcexConflictError."""

    @action("POST", "{run_id}/events")
    def events(self, run_id: int, payload: AgentEvents) -> None:
        """Add entries to the run's transcript."""

    def round(self, run_id: int, payload: AgentRound) -> list[dict]:
        """One model round, as `acex_ai.codec.Codec` events, read to the end. A model that failed ends them with an
        event of kind `error`."""
        text = self.rest.request(
            "POST",
            f"{self.path}/{run_id}/round",
            json=payload.model_dump(mode="json"),
            raw=True,
            timeout=self.ROUND_TIMEOUT,
        )
        return [json.loads(line) for line in text.splitlines() if line.strip()]


class NotificationDeliveries(Resource, ActionMixin):
    """The deliveries of notifications — `/workers/notifications/deliveries`: what a worker posts for each."""

    path = "/workers/notifications/deliveries"

    @action("GET", "{delivery_id}")
    def request(self, delivery_id: int) -> WebhookRequest:
        """Where the delivery goes, the message and its headers. The URL carries the right to post: never log it. A
        delivery that is not waiting to be sent raises AcexConflictError."""


class Workers(Resource, ActionMixin):
    """Workers — `/workers`."""

    path = "/workers"

    def __init__(self, rest: RestClient):
        super().__init__(rest)
        self.jobs = Jobs(rest)
        self.ai_runs = AIRunSteps(rest)
        self.notifications = NotificationDeliveries(rest)

    @action("POST", "connect")
    def connect(self, payload: WorkerConnectRequest) -> WorkerConnection:
        """The broker and queues for a worker that runs the given job types."""

    @action("GET", "job_types")
    def job_types(self) -> list[JobTypeInfo]:
        """Every job type the backend creates, and the queue that carries it."""
