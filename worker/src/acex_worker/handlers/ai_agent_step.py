"""One step of an AI agent's run: one model round and the tool calls it made.

The backend keeps the run and decides what comes after each step. The worker asks it for what the step runs with, gets
the model's round through the backend's gateway (the provider's key never leaves the backend), calls the tools as the
agent, with the agent's own token, and writes what the step added to the run's transcript as it goes.
"""

import asyncio
import json
import logging
from contextlib import AsyncExitStack

from acex_ai.codec import Codec
from acex_ai.events import PlanEvent, ToolCallEvent
from acex_ai.loop import LoopState, ToolLoop
from acex_ai.skills import Skill, SkillTool
from acex_ai.tools import LocalTool, PlanTool, Toolbox
from acex_ai.types import ConversationItem, ToolCall, ToolResult, ToolSpec, Turn, Usage
from acex_client import Acex
from acex_client.auth import BearerTokenAuth
from acex_client.http import SESSION_HEADER, RestClient
from acex_client.resources.tickets import Tickets
from acex_devkit.models.ai_run import (
    AgentEventIn,
    AgentEvents,
    AgentLoopState,
    AgentRound,
    AgentStep,
    AgentStepJob,
    AgentStepResult,
    AIRunEventKind,
    Report,
    Severity,
)
from acex_devkit.models.job import JobResponse
from acex_devkit.tickets import TicketFinish, TicketOutcome
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import ValidationError

from acex_worker.handlers.base_handler import Handler

log = logging.getLogger("acex_worker")

SEVERITIES = [severity.value for severity in Severity]

#: Ends a run with what the agent found. The harness decides where a report goes; the agent never does.
REPORT_TOOL = ToolSpec(
    name="report",
    description=(
        "End the run with what you found. Call it once, when you are done: the report is what reaches people, "
        "and the run ends after it. Nothing to report is a report too: severity `ok` and no findings."
    ),
    parameters={
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "What you checked and what you found, in a few sentences."},
            "severity": {"type": "string", "enum": SEVERITIES, "description": "The worst of the findings."},
            "findings": {
                "type": "array",
                "description": "The things that need attention, worst first.",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "What is wrong, in one line."},
                        "severity": {"type": "string", "enum": SEVERITIES},
                        "nodes": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "The node_id of each node it concerns.",
                        },
                        "detail": {"type": "string", "description": "What the tool results show."},
                        "suggested_action": {"type": "string", "description": "What a person could do about it."},
                    },
                    "required": ["title", "severity"],
                },
            },
        },
        "required": ["summary", "severity"],
    },
)


class ReportTool(LocalTool):
    spec = REPORT_TOOL

    async def run(self, call: ToolCall):
        try:
            report = Report.model_validate(call.arguments)
        except ValidationError as exc:
            error = f"Not a valid report, nothing was kept: {exc}. Call report again with it fixed."
            yield ToolResult(call.id, call.name, json.dumps({"error": error}))
            return
        yield report
        yield self.shown(call, "The report is kept, and the run ends after this step. Call no more tools.")


#: Ends a turn on a ticket: in place of `report` when the run is one.
FINISH_TICKET_TOOL = ToolSpec(
    name="finish_ticket",
    description=(
        "End your turn on the ticket, once, when you are done: your one comment on it, and where the ticket goes. "
        "`waiting` when you asked something, `resolved` when it is done, `handed_over` to a person, a group or "
        "another agent when it needs them. The run ends after it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "outcome": {"type": "string", "enum": [outcome.value for outcome in TicketOutcome]},
            "comment": {
                "type": "string",
                "maxLength": 3000,
                "description": (
                    "What you saw, with where you saw it; what you conclude; the next step or your numbered "
                    "questions. Short, and without repeating the ticket."
                ),
            },
            "assignee": {
                "type": "object",
                "description": "Whom the ticket is handed over to: for `handed_over` only.",
                "properties": {
                    "kind": {"type": "string", "enum": ["person", "group", "agent"]},
                    "ref": {"type": "string", "description": "A person's e-mail, a group's or an agent's name."},
                },
                "required": ["kind", "ref"],
            },
        },
        "required": ["outcome", "comment"],
    },
)


class FinishTicketTool(LocalTool):
    """Finishes the turn as the agent, with its own token, so its identity decides whether it may."""

    spec = FINISH_TICKET_TOOL
    #: How severe the run's report is, by how the turn left the ticket.
    SEVERITIES = {
        TicketOutcome.resolved: Severity.ok,
        TicketOutcome.waiting: Severity.info,
        TicketOutcome.handed_over: Severity.info,
    }

    def __init__(self, client: Acex, step: AgentStep):
        rest = RestClient(
            client.api_url,
            BearerTokenAuth(step.access_token),
            verify=client.verify,
            timeout=client.timeout,
            session_id=f"ai-run-{step.run_id}",
        )
        self.tickets = Tickets(rest)
        self.ticket_id = step.ticket_id

    async def run(self, call: ToolCall):
        try:
            finish = TicketFinish.model_validate(call.arguments)
            await asyncio.to_thread(self.tickets.finish, id=self.ticket_id, payload=finish)
        except Exception as exc:  # what the model sent, or what the API refused: the model fixes it and calls again
            error = f"The turn is not finished: {exc}. Call finish_ticket again with it fixed."
            yield ToolResult(call.id, call.name, json.dumps({"error": error}))
            return
        yield Report(summary=finish.comment, severity=self.SEVERITIES[finish.outcome])
        yield self.shown(call, "The ticket is answered, and the run ends after this step. Call no more tools.")


class GatewaySession:
    """The model, through the backend's gateway. The backend builds the round's conversation from the run's stored
    transcript, picks the model and records what the round used; the worker only says which tools it offers."""

    def __init__(self, client: Acex, step: AgentStep):
        self.client = client
        self.run_id = step.run_id
        self.step = step.step
        self.task = f"agent {step.agent_name}, run {step.run_id}"

    async def stream(self, turn: Turn):
        request = AgentRound(
            step=self.step,
            tools=[Codec.dump_tool(tool) for tool in turn.tools],
            tool_choice=turn.tool_choice,
            max_tokens=turn.max_tokens,
        )
        events = await asyncio.to_thread(self.client.workers.ai_runs.round, self.run_id, request)
        for data in events:
            if data.get("kind") == "error":
                raise RuntimeError(f"The model failed: {data.get('message') or 'no reason given'}")
            yield Codec.load_event(data)

    def usage_details(self, usage: Usage) -> dict | None:
        """None: the gateway records who answered each round and what it cost."""
        return None


class StepEntries:
    """What a step adds to the run's transcript: the conversation's new items, in order with what is shown next to
    them (a plan, a tool call's progress, the report)."""

    def __init__(self, conversation: list[ConversationItem]):
        self.conversation = conversation
        self.sent = len(conversation)

    def take(self, event=None) -> list[AgentEventIn]:
        """The items added since the last take, and the entry of `event` after them."""
        items = self.conversation[self.sent :]
        self.sent = len(self.conversation)
        entries = [self.item(item) for item in items]
        shown = self.shown(event)
        if shown is not None:
            entries.append(shown)
        return entries

    @staticmethod
    def item(item: ConversationItem) -> AgentEventIn:
        data = Codec.dump_item(item)
        return AgentEventIn(kind=data.pop("kind"), data=data)

    @staticmethod
    def shown(event) -> AgentEventIn | None:
        if isinstance(event, PlanEvent):
            steps = [
                {
                    "description": str(step["description"]),
                    "tool": step["tool"] if isinstance(step.get("tool"), str) else None,
                }
                for step in event.steps
                if step.get("description")
            ]
            return AgentEventIn(kind=AIRunEventKind.plan, data={"goal": event.goal, "steps": steps})
        if isinstance(event, ToolCallEvent):
            data = {"name": event.name, "status": event.status, "error": event.error}
            return AgentEventIn(kind=AIRunEventKind.tool_call, data=data)
        if isinstance(event, Report):
            return AgentEventIn(kind=AIRunEventKind.report, data=event.model_dump(mode="json"))
        return None


class HandleAgentStep(Handler):
    """Runs one step of an AI agent's run and gives back where the tool loop stands after it."""

    def handle(self, client: Acex, job: JobResponse) -> AgentStepResult:
        ref = AgentStepJob.model_validate(job.data)
        step = client.workers.ai_runs.step(run_id=ref.run_id, step=ref.step)
        return asyncio.run(self.run(client, step))

    async def run(self, client: Acex, step: AgentStep) -> AgentStepResult:
        conversation = Codec.load_conversation(step.conversation)
        state = LoopState.load(step.loop_state.model_dump() if step.loop_state else None)
        entries = StepEntries(conversation)
        async with AsyncExitStack() as stack:
            mcp, tools = await self.open_mcp(stack, step)
            toolbox = Toolbox(local=self.local_tools(client, step), mcp=mcp, mcp_tools=tools)
            loop = ToolLoop(
                GatewaySession(client, step), toolbox, max_rounds=step.max_rounds, max_tokens=step.max_output_tokens
            )
            async for piece in loop.step(conversation, state):
                if not isinstance(piece, str):  # the answer's text is in the conversation
                    await self.write(client, step, entries.take(piece))
        await self.write(client, step, entries.take())
        log.info(f"AI run {step.run_id} step {step.step}: {state.phase} after {state.rounds} rounds")
        return AgentStepResult(loop_state=AgentLoopState.model_validate(state.dump()))

    @classmethod
    def local_tools(cls, client: Acex, step: AgentStep) -> tuple[LocalTool, ...]:
        """`plan` and `report`, or `finish_ticket` in place of `report` on a turn on a ticket, and `load_skill` when
        the agent has skills."""
        skills = [Skill(skill.name, skill.description, skill.instructions) for skill in step.skills]
        ends = FinishTicketTool(client, step) if step.ticket_id else ReportTool()
        return (PlanTool(), ends, *([SkillTool(skills)] if skills else []))

    @staticmethod
    async def open_mcp(stack: AsyncExitStack, step: AgentStep) -> tuple[Client, list]:
        """ACE-X's tools, called as the agent: the identity provider decides through the agent's token which it may
        call. Its calls are one session in the audit log."""
        if step.mcp_server_url is None:
            raise RuntimeError(
                "No MCP server is configured, so the agent has no tools: set ACEX_AI_OPS_MCP_SERVER_URL."
            )
        headers = {"Authorization": f"Bearer {step.access_token}", SESSION_HEADER: f"ai-run-{step.run_id}"}
        mcp = Client(StreamableHttpTransport(url=step.mcp_server_url, headers=headers))
        try:
            await stack.enter_async_context(mcp)
            return mcp, await mcp.list_tools()
        except Exception as exc:
            raise RuntimeError(f"The MCP server at {step.mcp_server_url} could not be reached: {exc}") from exc

    @staticmethod
    async def write(client: Acex, step: AgentStep, entries: list[AgentEventIn]) -> None:
        if entries:
            payload = AgentEvents(step=step.step, events=entries)
            await asyncio.to_thread(client.workers.ai_runs.events, run_id=step.run_id, payload=payload)
