"""A run's transcript, report and what it asked about, between the API's objects and the tables' columns.

The API gives each entry of the transcript as `kind` and `data`, the shape `acex_ai.codec.Codec` writes for the
conversation. The tables keep the same in columns: an entry's own in `ai_run_event`, an answer's tool calls in
`ai_run_tool_call`, a plan's steps in `ai_run_plan_step`, and the report's findings in `ai_finding`. Tool arguments and
a provider's reasoning state have no structure of their own and are kept as serialized text.
"""

import json
from datetime import UTC, datetime
from typing import Any, Literal

from acex.models.ai_run import AIFinding, AIFindingNode, AIRun, AIRunEntity, AIRunEvent, AIRunPlanStep, AIRunToolCall
from acex_ai.codec import Codec
from acex_ai.types import ConversationItem
from acex_devkit.models.ai_run import AgentEventIn, AIRunEventKind, Finding, Report
from acex_devkit.models.ai_run import AIRunEntity as AIRunEntityResponse
from acex_devkit.models.ai_run import AIRunEvent as AIRunEventResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import func
from sqlmodel import col, delete, select


class TranscriptInvalid(ValueError):
    """An entry's data does not fit its kind."""


class MessageData(BaseModel):
    role: Literal["system", "user", "assistant"]
    text: str


class ToolCallData(BaseModel):
    id: str
    name: str
    arguments: dict | None = None
    raw_arguments: str = ""


class AssistantData(BaseModel):
    text: str = ""
    tool_calls: list[ToolCallData] = []
    state: Any = None


class ToolResultData(BaseModel):
    call_id: str
    name: str
    output: str


class PlanStepData(BaseModel):
    description: str
    tool: str | None = None


class PlanData(BaseModel):
    goal: str | None = None
    steps: list[PlanStepData] = []


class ToolProgressData(BaseModel):
    name: str
    status: str
    error: str | None = None


class UsageData(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int | None = None
    cached_tokens: int | None = None
    provider: str | None = None
    model: str | None = None
    cost: float | None = None
    currency: str | None = None


class StateData(BaseModel):
    state: str
    error: str | None = None


class ErrorData(BaseModel):
    message: str


class Transcript:
    #: How each kind's data is read before it is written.
    DATA = {
        AIRunEventKind.message: MessageData,
        AIRunEventKind.assistant: AssistantData,
        AIRunEventKind.tool_result: ToolResultData,
        AIRunEventKind.plan: PlanData,
        AIRunEventKind.tool_call: ToolProgressData,
        AIRunEventKind.report: Report,
        AIRunEventKind.usage: UsageData,
        AIRunEventKind.state: StateData,
        AIRunEventKind.error: ErrorData,
    }
    #: The arguments of a tool call that name what it is about.
    ENTITY_ARGUMENTS = {"node_id": "node", "node_ids": "node", "site": "site", "region": "region"}
    #: The columns of a usage entry, by the same names as its data.
    USAGE = tuple(UsageData.model_fields)

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    @classmethod
    def parse(cls, event: AgentEventIn) -> BaseModel:
        try:
            return cls.DATA[event.kind].model_validate(event.data)
        except ValidationError as exc:
            raise TranscriptInvalid(f"Not a {event.kind} entry: {exc}") from exc

    @classmethod
    def write(cls, session, run: AIRun, events: list[AgentEventIn], step: int | None = None) -> None:
        """Add the entries after the run's last, each with what its kind holds; a report is kept on the run too, and
        the nodes, sites and regions an answer's tool calls name are added to what the run asked about."""
        parsed = [(event.kind, cls.parse(event)) for event in events]
        last = session.exec(select(func.max(AIRunEvent.seq)).where(AIRunEvent.run_id == run.id)).one() or 0
        step = run.step if step is None else step
        for seq, (kind, data) in enumerate(parsed, start=last + 1):
            row = AIRunEvent(run_id=run.id, seq=seq, step=step, kind=kind, **cls.columns(kind, data))
            session.add(row)
            session.flush()
            if kind == AIRunEventKind.assistant:
                cls.add_calls(session, row, data)
                cls.add_entities(session, run, data)
            elif kind == AIRunEventKind.plan:
                session.add_all(
                    AIRunPlanStep(event_id=row.id, position=i, description=s.description, tool=s.tool)
                    for i, s in enumerate(data.steps)
                )
            elif kind == AIRunEventKind.report:
                cls.keep_report(session, run, data)
        session.flush()

    @classmethod
    def columns(cls, kind: AIRunEventKind, data: BaseModel) -> dict:
        """The columns of `ai_run_event` an entry of the kind fills."""
        if kind == AIRunEventKind.message:
            return {"role": data.role, "text": data.text}
        if kind == AIRunEventKind.assistant:
            state = json.dumps(data.state) if data.state is not None else None
            return {"text": data.text, "provider_state": state}
        if kind == AIRunEventKind.tool_result:
            return {"call_id": data.call_id, "tool_name": data.name, "output": data.output}
        if kind == AIRunEventKind.plan:
            return {"text": data.goal}
        if kind == AIRunEventKind.tool_call:
            return {"tool_name": data.name, "status": data.status, "error": data.error}
        if kind == AIRunEventKind.usage:
            return data.model_dump()
        if kind == AIRunEventKind.state:
            return {"state": data.state, "error": data.error}
        if kind == AIRunEventKind.error:
            return {"error": data.message}
        return {}  # a report is kept on the run and in ai_finding

    @staticmethod
    def add_calls(session, row: AIRunEvent, data: AssistantData) -> None:
        session.add_all(
            AIRunToolCall(
                event_id=row.id,
                position=i,
                call_id=call.id,
                name=call.name,
                arguments=json.dumps(call.arguments) if call.arguments is not None else None,
                raw_arguments=call.raw_arguments,
            )
            for i, call in enumerate(data.tool_calls)
        )

    @classmethod
    def add_entities(cls, session, run: AIRun, data: AssistantData) -> None:
        named = set()
        for call in data.tool_calls:
            for key, value in (call.arguments or {}).items():
                kind = cls.ENTITY_ARGUMENTS.get(key)
                for ref in value if isinstance(value, list) else [value]:
                    if kind is not None and isinstance(ref, int | str) and str(ref).strip():
                        named.add((kind, str(ref).strip()))
        known = set(session.exec(select(AIRunEntity.kind, AIRunEntity.ref).where(AIRunEntity.run_id == run.id)).all())
        session.add_all(AIRunEntity(run_id=run.id, kind=kind, ref=ref) for kind, ref in sorted(named - known))

    @staticmethod
    def keep_report(session, run: AIRun, report: Report) -> None:
        """The report on the run, in place of one made before."""
        run.summary, run.severity = report.summary, report.severity
        findings = select(AIFinding.id).where(AIFinding.run_id == run.id)
        session.exec(delete(AIFindingNode).where(col(AIFindingNode.finding_id).in_(findings)))
        session.exec(delete(AIFinding).where(AIFinding.run_id == run.id))
        for position, finding in enumerate(report.findings):
            row = AIFinding(
                run_id=run.id,
                position=position,
                title=finding.title,
                severity=finding.severity,
                detail=finding.detail,
                suggested_action=finding.suggested_action,
            )
            session.add(row)
            session.flush()
            session.add_all(AIFindingNode(finding_id=row.id, node_id=node) for node in dict.fromkeys(finding.nodes))

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    @classmethod
    def entries(cls, session, run: AIRun, after: int = 0, limit: int = 500) -> list[AIRunEventResponse]:
        rows = session.exec(
            select(AIRunEvent)
            .where(AIRunEvent.run_id == run.id, AIRunEvent.seq > after)
            .order_by(AIRunEvent.seq)
            .limit(limit)
        ).all()
        calls, steps = cls.children(session, rows)
        report = cls.report(session, run)
        return [
            AIRunEventResponse(
                seq=row.seq,
                step=row.step,
                kind=row.kind,
                data=cls.data(row, calls.get(row.id, []), steps.get(row.id, []), report),
                created_at=cls.aware(row.created_at),
            )
            for row in rows
        ]

    @classmethod
    def conversation(cls, session, run_id: int) -> list[ConversationItem]:
        """The conversation as the model is to see it."""
        rows = session.exec(
            select(AIRunEvent)
            .where(AIRunEvent.run_id == run_id, col(AIRunEvent.kind).in_(Codec.ITEMS))
            .order_by(AIRunEvent.seq)
        ).all()
        calls, _ = cls.children(session, rows)
        return [Codec.load_item({**cls.data(row, calls.get(row.id, []), [], None), "kind": row.kind}) for row in rows]

    @classmethod
    def data(
        cls, row: AIRunEvent, calls: list[AIRunToolCall], steps: list[AIRunPlanStep], report: Report | None
    ) -> dict:
        """An entry's data, as the API gives it."""
        kind = row.kind
        if kind == AIRunEventKind.message:
            return {"role": row.role, "text": row.text or ""}
        if kind == AIRunEventKind.assistant:
            return {
                "text": row.text or "",
                "tool_calls": [cls.call(call) for call in calls],
                "state": json.loads(row.provider_state) if row.provider_state is not None else None,
            }
        if kind == AIRunEventKind.tool_result:
            return {"call_id": row.call_id, "name": row.tool_name, "output": row.output or ""}
        if kind == AIRunEventKind.plan:
            return {"goal": row.text, "steps": [{"description": s.description, "tool": s.tool} for s in steps]}
        if kind == AIRunEventKind.tool_call:
            return {"name": row.tool_name, "status": row.status, "error": row.error}
        if kind == AIRunEventKind.usage:
            return {name: getattr(row, name) for name in cls.USAGE}
        if kind == AIRunEventKind.state:
            return {"state": row.state, "error": row.error}
        if kind == AIRunEventKind.error:
            return {"message": row.error}
        return report.model_dump(mode="json") if report is not None else {}

    @staticmethod
    def call(call: AIRunToolCall) -> dict:
        return {
            "id": call.call_id,
            "name": call.name,
            "arguments": json.loads(call.arguments) if call.arguments is not None else None,
            "raw_arguments": call.raw_arguments,
        }

    @staticmethod
    def children(session, rows: list[AIRunEvent]) -> tuple[dict, dict]:
        """The tool calls and plan steps of the entries, by entry, in order."""
        ids = [row.id for row in rows if row.kind in (AIRunEventKind.assistant, AIRunEventKind.plan)]
        calls: dict[int, list[AIRunToolCall]] = {}
        steps: dict[int, list[AIRunPlanStep]] = {}
        if not ids:
            return calls, steps
        query = select(AIRunToolCall).where(col(AIRunToolCall.event_id).in_(ids)).order_by(AIRunToolCall.position)
        for call in session.exec(query).all():
            calls.setdefault(call.event_id, []).append(call)
        query = select(AIRunPlanStep).where(col(AIRunPlanStep.event_id).in_(ids)).order_by(AIRunPlanStep.position)
        for step in session.exec(query).all():
            steps.setdefault(step.event_id, []).append(step)
        return calls, steps

    @staticmethod
    def report(session, run: AIRun) -> Report | None:
        if run.summary is None:
            return None
        rows = session.exec(select(AIFinding).where(AIFinding.run_id == run.id).order_by(AIFinding.position)).all()
        nodes: dict[int, list[int]] = {}
        if rows:
            query = (
                select(AIFindingNode)
                .where(col(AIFindingNode.finding_id).in_([row.id for row in rows]))
                .order_by(AIFindingNode.id)
            )
            for node in session.exec(query).all():
                nodes.setdefault(node.finding_id, []).append(node.node_id)
        findings = [
            Finding(
                title=row.title,
                severity=row.severity,
                nodes=nodes.get(row.id, []),
                detail=row.detail,
                suggested_action=row.suggested_action,
            )
            for row in rows
        ]
        return Report(summary=run.summary, severity=run.severity, findings=findings)

    @staticmethod
    def entities(session, run_id: int) -> list[AIRunEntityResponse]:
        rows = session.exec(
            select(AIRunEntity).where(AIRunEntity.run_id == run_id).order_by(AIRunEntity.kind, AIRunEntity.ref)
        ).all()
        return [AIRunEntityResponse(kind=row.kind, ref=row.ref) for row in rows]

    @staticmethod
    def aware(moment: datetime | None) -> datetime | None:
        """SQLite gives back naive datetimes; they are UTC."""
        return moment.replace(tzinfo=UTC) if moment is not None and moment.tzinfo is None else moment


__all__ = ["Transcript", "TranscriptInvalid"]
