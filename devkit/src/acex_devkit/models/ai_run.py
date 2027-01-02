"""Runs of AI agents: one execution of a task by an agent, kept as a state machine and a structured transcript.

A run goes a step at a time: each step is one model round and the tool calls it made, run as a short job by a worker.
The backend keeps the run's state between steps and decides what comes next; the worker asks the backend's model
gateway for the round, so no provider secret leaves the backend, and calls the tools as the agent.
"""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from acex_devkit.models.ai_skill import AgentSkill
from acex_devkit.models.base import PersistedResponse
from acex_devkit.models.notification import DeliveryResponse


class AIRunState(StrEnum):
    queued = "queued"
    running = "running"
    #: Parked until a slow tool is done, holding no worker.
    waiting = "waiting"
    succeeded = "succeeded"
    failed = "failed"
    #: A budget ran out: rounds, tokens or time.
    stopped = "stopped"
    cancelled = "cancelled"


#: The states of a run that is still going.
LIVE_RUN_STATES = (AIRunState.queued, AIRunState.running, AIRunState.waiting)


class Severity(StrEnum):
    ok = "ok"
    info = "info"
    warning = "warning"
    critical = "critical"


class Finding(BaseModel):
    """One thing a report says needs attention."""

    title: str = Field(min_length=1)
    severity: Severity
    #: The nodes it concerns, by id.
    nodes: list[int] = []
    detail: str | None = None
    #: What a person could do about it. The agent changes nothing itself.
    suggested_action: str | None = None


class Report(BaseModel):
    """What a run ends with. Nothing to report is a report too: severity `ok` and no findings."""

    summary: str = Field(min_length=1)
    severity: Severity
    findings: list[Finding] = []


class AIRunStart(BaseModel):
    #: What the agent is to do, as a person would ask it.
    task: str = Field(min_length=1)
    #: The notification destinations its report goes to, whatever its severity. None: the agent's own, each with its
    #: least severity. []: none.
    destination_ids: list[int] | None = None


class AIRunEntity(BaseModel):
    """A node, site or region a run asked about: what the run links to, and how a node's runs are found."""

    kind: Literal["node", "site", "region"]
    ref: str


class AIRunResponse(PersistedResponse):
    #: None once the agent is deleted; its name stays.
    agent_id: int | None = None
    agent_name: str
    #: The revision of the agent's persona the run started with.
    revision: int
    acex_version: str
    #: Who started the run: the user name of their token.
    started_by: str
    #: What started it: `manual` (Run now) or `ticket` (a turn on a ticket assigned to the agent); routines later.
    trigger: str = "manual"
    task: str
    state: AIRunState
    #: The step it is at, from 1.
    step: int = 0
    #: The model that answered first; every later round goes to it.
    provider: str | None = None
    model: str | None = None
    rounds: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float | None = None
    currency: str | None = None
    #: The limits the run started with: the agent's, within the installation's. Its time limit is `deadline`.
    max_rounds: int
    max_tokens: int | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    #: When the run is stopped if it is still going.
    deadline: datetime | None = None
    error: str | None = None
    #: The summary and severity of its report, when it made one.
    summary: str | None = None
    severity: Severity | None = None


class AIRunDetail(AIRunResponse):
    report: Report | None = None
    entities: list[AIRunEntity] = []
    #: Where its report is to go, and has gone.
    deliveries: list[DeliveryResponse] = []


class AIRunEventKind(StrEnum):
    # The conversation, as the model saw it.
    message = "message"
    assistant = "assistant"
    tool_result = "tool_result"
    # What the UI shows next to it.
    plan = "plan"
    tool_call = "tool_call"
    report = "report"
    # Written by the backend.
    usage = "usage"
    state = "state"
    error = "error"


#: The kinds a worker sends; the rest only the backend writes.
WORKER_EVENT_KINDS = (
    AIRunEventKind.message,
    AIRunEventKind.assistant,
    AIRunEventKind.tool_result,
    AIRunEventKind.plan,
    AIRunEventKind.tool_call,
    AIRunEventKind.report,
)


class AIRunEvent(BaseModel):
    """One entry of a run's transcript, in order by `seq`."""

    seq: int
    step: int
    kind: AIRunEventKind
    data: dict
    created_at: datetime


# ── What a worker and the backend tell each other ───────────────────


class AgentRunJob(BaseModel):
    """The data of a run's job, which its steps' jobs run under."""

    run_id: int


class AgentStepJob(BaseModel):
    """The data of a step's job."""

    run_id: int
    step: int


class AgentLoopState(BaseModel):
    """Where the tool loop stands between steps: the fields of `acex_ai.loop.LoopState` that carry over, by the same
    names, so that `AgentLoopState.model_validate(state.dump())` and `LoopState.load(loop_state.model_dump())` turn one
    into the other."""

    #: `tools` while the model may still call tools, `closing` once it must answer, `done` when it has.
    phase: Literal["tools", "closing", "done"] = "tools"
    rounds: int = 0
    corrections: int = 0
    used_tools: bool = False
    closing_attempts: int = 0
    answered: bool = False


class AgentStepResult(BaseModel):
    """Where the tool loop stands after the step, to go on from in the next."""

    loop_state: AgentLoopState


class AgentStep(BaseModel):
    """What a worker runs a step with."""

    run_id: int
    step: int
    agent_name: str
    #: The conversation so far, as `acex_ai.codec.Codec` items.
    conversation: list[dict]
    #: Where the tool loop stood after the last step; None before the first.
    loop_state: AgentLoopState | None = None
    #: How many rounds the run may take in all.
    max_rounds: int
    #: The most a round's answer may be, in tokens; None leaves it to the model.
    max_output_tokens: int | None = None
    #: The agent's own access token, to call ACE-X's tools as the agent. Short-lived, for this step.
    access_token: str
    mcp_server_url: str | None = None
    #: The skills the agent has now, which its `load_skill` tool gives.
    skills: list[AgentSkill] = []
    #: The ticket the run is a turn on, when it is one: the run ends with `finish_ticket` instead of `report`.
    ticket_id: str | None = None


class AgentEventIn(BaseModel):
    kind: AIRunEventKind
    data: dict


class AgentEvents(BaseModel):
    """Entries of the transcript, from the worker running `step`."""

    step: int
    events: list[AgentEventIn]


class AgentRound(BaseModel):
    """A worker's request for a model round. The conversation is the run's own, as stored: the model sees nothing that
    is not in the transcript."""

    step: int
    #: The tools offered, as `acex_ai.codec.Codec` tools.
    tools: list[dict] = []
    tool_choice: Literal["auto", "none"] = "auto"
    max_tokens: int | None = None


__all__ = [
    "LIVE_RUN_STATES",
    "WORKER_EVENT_KINDS",
    "AIRunDetail",
    "AIRunEntity",
    "AIRunEvent",
    "AIRunEventKind",
    "AIRunResponse",
    "AIRunStart",
    "AIRunState",
    "AgentEventIn",
    "AgentEvents",
    "AgentLoopState",
    "AgentRound",
    "AgentRunJob",
    "AgentStep",
    "AgentStepJob",
    "AgentStepResult",
    "Finding",
    "Report",
    "Severity",
]
