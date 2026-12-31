"""The tools a model is offered: local ones handled in-process, and the MCP server's."""

import json
from collections.abc import AsyncIterator

from fastmcp import Client

from .events import PlanEvent, ToolCallEvent
from .types import ToolCall, ToolResult, ToolSpec

#: Commits the model to an approach before acting. The steps become a
#: checklist in the UI that the following tool calls tick off. Planning also
#: improves the work: naming the lookups up front is what turns "this might
#: affect downstream devices" into actually checking each neighbour.
PLAN_TOOL = ToolSpec(
    name="plan",
    description=(
        "State the lookups you are about to make, before making them. Call this FIRST "
        "whenever answering will take more than one tool call — for example a "
        "configuration change whose impact depends on other devices, where you need to "
        "work out which neighbours to check and then check each one. Listing the steps "
        "is how you commit to verifying something instead of speculating about it. "
        "The steps are shown to the user as a checklist which ticks off as you go, so "
        "do not repeat the plan in your reply text. Skip this tool for anything a "
        "single lookup answers."
    ),
    parameters={
        "type": "object",
        "properties": {
            "goal": {
                "type": "string",
                "description": "One short line naming what you are trying to establish.",
            },
            "steps": {
                "type": "array",
                "description": (
                    "The steps, in the order you will do them. Be concrete: name the "
                    "device, port or snapshot each step concerns rather than writing "
                    "'check the neighbours'. If a step depends on what an earlier step "
                    "returns, say so in its description."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "description": {
                            "type": "string",
                            "description": "What this step establishes, in a few words.",
                        },
                        "tool": {
                            "type": "string",
                            "description": (
                                "The tool you intend to use for this step, if you already "
                                "know which one. Use the exact tool name."
                            ),
                        },
                    },
                    "required": ["description"],
                },
            },
        },
        "required": ["steps"],
    },
)


class LocalTool:
    """A tool handled in-process, never forwarded to MCP, so it works when MCP is unconfigured or unreachable. A
    subclass gives its `spec` and runs a call whose arguments are a JSON object."""

    spec: ToolSpec

    async def run(self, call: ToolCall) -> AsyncIterator:
        """Yields events for the UI, and the ToolResult for the model last."""
        raise NotImplementedError
        yield

    @staticmethod
    def shown(call: ToolCall, note: str) -> ToolResult:
        """The result of a tool whose effect is something shown to the user."""
        return ToolResult(call.id, call.name, json.dumps({"status": "shown_to_user", "note": note}))


class PlanTool(LocalTool):
    spec = PLAN_TOOL

    async def run(self, call: ToolCall):
        steps = [step for step in (call.arguments.get("steps") or []) if isinstance(step, dict)]
        yield PlanEvent(call.arguments.get("goal"), steps)
        yield self.shown(
            call,
            "The plan is now a checklist in the UI. Carry out step one; the checklist "
            "ticks off as you call each tool. Don't restate the plan in your reply — "
            "report what you found. If a lookup changes the picture, follow the new "
            "lead rather than the original list.",
        )


class Schemas:
    """Tool schemas as every provider reads them. Some providers turn a model's tool call into JSON themselves and quote
    a value only when they find in the schema that it is a string: behind `anyOf` and a `$ref` (an optional enum, as
    pydantic writes it) they do not, and send it unquoted. So each `$ref` is replaced by what it points to; the schema
    means the same."""

    #: How deep `$ref`s are followed; a model that refers to itself is left as a plain object below that.
    DEPTH = 8

    @classmethod
    def inline(cls, schema: dict) -> dict:
        defs = schema.get("$defs") or schema.get("definitions") or {}
        if not defs:
            return schema
        rest = {key: value for key, value in schema.items() if key not in ("$defs", "definitions")}
        return cls.resolve(rest, defs, 0)

    @classmethod
    def resolve(cls, node, defs: dict, depth: int):
        if isinstance(node, list):
            return [cls.resolve(item, defs, depth) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.rsplit("/", 1)[-1] in defs:
            if depth >= cls.DEPTH:
                return {"type": "object"}
            target = cls.resolve(defs[ref.rsplit("/", 1)[-1]], defs, depth + 1)
            siblings = {key: cls.resolve(value, defs, depth) for key, value in node.items() if key != "$ref"}
            return {**target, **siblings}
        return {key: cls.resolve(value, defs, depth) for key, value in node.items()}


class Toolbox:
    """The tools of one request and how to run a call to each."""

    def __init__(self, local: tuple[LocalTool, ...] = (), mcp: Client | None = None, mcp_tools: list | None = None):
        self.mcp = mcp
        self.local = {tool.spec.name: tool for tool in local}
        remote = [self.from_mcp(tool) for tool in mcp_tools or []]
        #: The MCP tools' schemas, to check a call's arguments against before it is sent.
        self.schemas = {spec.name: spec.parameters for spec in remote}
        self.specs = remote + [tool.spec for tool in local]

    @staticmethod
    def from_mcp(tool) -> ToolSpec:
        """MCP calls the JSON schema `input_schema` (`inputSchema` before mcp 2); providers call it `parameters`. Its
        `$ref`s are resolved (see `Schemas`)."""
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
        return ToolSpec(
            tool.name, tool.description or "", Schemas.inline(schema or {"type": "object", "properties": {}})
        )

    async def run(self, call: ToolCall):
        """Run one call. Yields UI events, and the ToolResult for the model last."""
        if call.arguments is None:
            problem = self.not_json(call)
            yield ToolCallEvent(call.name, "error", problem)
            yield ToolResult(call.id, call.name, self.encode({"error": problem}))
            return

        if call.name in self.local:
            async for item in self.local[call.name].run(call):
                yield item
            return

        if self.mcp is None:
            yield ToolCallEvent(call.name, "error", "MCP tool server unavailable")
            yield ToolResult(call.id, call.name, self.encode({"error": "MCP tool server unavailable"}))
            return

        problem = self.argument_problem(call)
        if problem is not None:
            yield ToolCallEvent(call.name, "error", problem)
            yield ToolResult(call.id, call.name, self.encode({"error": problem}))
            return

        yield ToolCallEvent(call.name, "running")
        try:
            result = await self.mcp.call_tool(call.name, arguments=call.arguments)
        except Exception as exc:
            yield ToolCallEvent(call.name, "error", str(exc))
            yield ToolResult(call.id, call.name, self.encode({"error": str(exc)}))
            return
        text = "".join(c.text for c in result.content if hasattr(c, "text")).strip()
        try:
            output = json.loads(text)
        except json.JSONDecodeError:
            output = text
        yield ToolCallEvent(call.name, "ok")
        yield ToolResult(call.id, call.name, self.encode(output))

    @staticmethod
    def not_json(call: ToolCall) -> str:
        """Why a call's arguments were not a JSON object, with what the model sent, so that it can write them again
        rather than repeat them."""
        try:
            json.loads(call.raw_arguments)
            reason = "they are JSON, but not an object"
        except ValueError as exc:
            reason = str(exc)
        sent = call.raw_arguments if len(call.raw_arguments) <= 500 else f"{call.raw_arguments[:500]}…"
        return (
            f"The arguments of {call.name} were not a JSON object ({reason}), so it was not called. Write them as one "
            f"JSON object, with every string in double quotes. You sent: {sent}"
        )

    def argument_problem(self, call: ToolCall) -> str | None:
        """What the tool's schema already says is wrong with a call, in words a model can act on: arguments the tool
        does not take, or required ones left out. Their values are left to the tool to check."""
        schema = self.schemas.get(call.name) or {}
        properties = schema.get("properties")
        if not properties:
            return None
        required = schema.get("required", [])
        unknown = [] if schema.get("additionalProperties") else [a for a in call.arguments if a not in properties]
        missing = [name for name in required if name not in call.arguments]
        if not unknown and not missing:
            return None
        problems = []
        if unknown:
            problems.append(f"has no argument {self.names(unknown)}")
        if missing:
            problems.append(f"needs {self.names(missing)}")
        takes = ", ".join(f"{name} (required)" if name in required else name for name in properties)
        return f"{call.name} {' and '.join(problems)}. It takes: {takes}. Call it again with only those."

    @staticmethod
    def names(names: list[str]) -> str:
        return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"

    @staticmethod
    def encode(value) -> str:
        return json.dumps(value)
