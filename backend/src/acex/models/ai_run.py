"""The runs of AI agents, their transcript and their reports, in plain columns.

What has a structure is columns and child tables. Two things have none of their own and are kept as text the
database never looks into: the arguments of a tool call, which follow the tool's schema, and a provider's reasoning
state, which is handed back to the provider as it came.
"""

from datetime import UTC, datetime

from acex.models.notification import NotificationDestination
from acex_devkit.models.ai_run import AIRunState
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class Columns:
    """The kinds of column these tables share."""

    @staticmethod
    def now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def moment(nullable: bool = True, **kwargs) -> Column:
        return Column(DateTime(timezone=True), nullable=nullable, **kwargs)

    @staticmethod
    def text() -> Column:
        return Column(Text, nullable=True)

    @staticmethod
    def run_id(index: bool = True) -> Column:
        return Column(Integer, ForeignKey("ai_run.id", ondelete="CASCADE"), nullable=False, index=index)


class AIRun(SQLModel, table=True):
    """One run of an agent: its state between steps, what it has used, and its report."""

    __tablename__ = "ai_run"

    id: int | None = Field(default=None, primary_key=True)
    agent_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("ai_agent.id", ondelete="SET NULL"), nullable=True, index=True),
    )
    agent_name: str
    #: The orchestrated job the run's steps run under.
    job_id: int | None = Field(
        default=None, sa_column=Column(Integer, ForeignKey("job.id", ondelete="SET NULL"), nullable=True)
    )
    revision: int
    acex_version: str
    started_by: str
    trigger: str = "manual"
    task: str = Field(sa_column=Column(Text, nullable=False))
    #: An `AIRunState`. A plain string, so a new state needs no migration.
    state: str = Field(default=AIRunState.queued, sa_column=Column(String, nullable=False, index=True))
    step: int = 0
    # Where the tool loop stands after the last step (`AgentLoopState`); no phase before the first.
    loop_phase: str | None = None
    loop_rounds: int = 0
    loop_corrections: int = 0
    loop_used_tools: bool = False
    loop_closing_attempts: int = 0
    loop_answered: bool = False
    #: The model that answered the first round; every later round goes to it.
    provider: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    rounds: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float | None = None
    currency: str | None = None
    #: The limits the run started with: the agent's, within the installation's.
    max_rounds: int
    max_tokens: int | None = None
    created_at: datetime = Field(default_factory=Columns.now, sa_column=Columns.moment(False, index=True))
    started_at: datetime | None = Field(default=None, sa_column=Columns.moment())
    finished_at: datetime | None = Field(default=None, sa_column=Columns.moment())
    deadline: datetime | None = Field(default=None, sa_column=Columns.moment())
    error: str | None = Field(default=None, sa_column=Columns.text())
    #: The report, once the agent made one: its summary and severity here, its findings in `ai_finding`.
    summary: str | None = Field(default=None, sa_column=Columns.text())
    severity: str | None = None


class AIFinding(SQLModel, table=True):
    """One finding of a run's report."""

    __tablename__ = "ai_finding"

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(sa_column=Columns.run_id())
    position: int
    title: str = Field(sa_column=Column(Text, nullable=False))
    severity: str
    detail: str | None = Field(default=None, sa_column=Columns.text())
    suggested_action: str | None = Field(default=None, sa_column=Columns.text())


class AIFindingNode(SQLModel, table=True):
    """A node a finding concerns."""

    __tablename__ = "ai_finding_node"
    __table_args__ = (UniqueConstraint("finding_id", "node_id", name="uq_ai_finding_node"),)

    id: int | None = Field(default=None, primary_key=True)
    finding_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ai_finding.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    node_id: int = Field(index=True)


class AIRunEvent(SQLModel, table=True):
    """One entry of a run's transcript. Which columns an entry fills depends on its kind (`AIRunEventKind`)."""

    __tablename__ = "ai_run_event"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_ai_run_event_seq"),)

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(sa_column=Columns.run_id(index=False))
    #: The entry's place in the transcript, from 1.
    seq: int
    step: int
    #: An `AIRunEventKind`.
    kind: str = Field(sa_column=Column(String, nullable=False))
    created_at: datetime = Field(default_factory=Columns.now, sa_column=Columns.moment(False))
    # A message (role, text), an answer (text, its tool calls in `ai_run_tool_call`, provider_state), a plan (text is
    # its goal, its steps in `ai_run_plan_step`).
    role: str | None = None
    text: str | None = Field(default=None, sa_column=Columns.text())
    #: What the provider needs back in the next round, as it gave it, serialized.
    provider_state: str | None = Field(default=None, sa_column=Columns.text())
    # A tool's result (call_id, tool_name, output), and a tool call's progress (tool_name, status, error).
    call_id: str | None = None
    tool_name: str | None = None
    output: str | None = Field(default=None, sa_column=Columns.text())
    status: str | None = None
    # A change of the run's state (state, error), or an error.
    state: str | None = None
    error: str | None = Field(default=None, sa_column=Columns.text())
    # What a round used.
    provider: str | None = None
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_tokens: int | None = None
    cost: float | None = None
    currency: str | None = None


class AIRunToolCall(SQLModel, table=True):
    """A tool call an answer made."""

    __tablename__ = "ai_run_tool_call"

    id: int | None = Field(default=None, primary_key=True)
    event_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ai_run_event.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    position: int
    call_id: str
    name: str
    #: The arguments as an object, serialized; none when the model's were not an object.
    arguments: str | None = Field(default=None, sa_column=Columns.text())
    #: What the model sent, as it sent it.
    raw_arguments: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))


class AIRunPlanStep(SQLModel, table=True):
    """A step of a plan the agent made."""

    __tablename__ = "ai_run_plan_step"

    id: int | None = Field(default=None, primary_key=True)
    event_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ai_run_event.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    position: int
    description: str = Field(sa_column=Column(Text, nullable=False))
    tool: str | None = None


class AIRunDestination(SQLModel, table=True):
    """A notification destination a run's report is to go to, from the least severity given: the agent's, or every
    severity for one a person chose for the task."""

    __tablename__ = "ai_run_destination"
    __table_args__ = (UniqueConstraint("run_id", "destination_id", name="uq_ai_run_destination"),)

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(sa_column=Columns.run_id())
    destination_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey(f"{NotificationDestination.__tablename__}.id", ondelete="CASCADE"), nullable=False
        )
    )
    #: A `Severity`.
    min_severity: str


class AIRunEntity(SQLModel, table=True):
    """A node, site or region a run asked about."""

    __tablename__ = "ai_run_entity"
    __table_args__ = (
        UniqueConstraint("run_id", "kind", "ref", name="uq_ai_run_entity"),
        Index("ix_ai_run_entity_ref", "kind", "ref"),
    )

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(sa_column=Columns.run_id(index=False))
    kind: str
    ref: str


__all__ = [
    "AIFinding",
    "AIFindingNode",
    "AIRun",
    "AIRunDestination",
    "AIRunEntity",
    "AIRunEvent",
    "AIRunPlanStep",
    "AIRunToolCall",
]
