"""The conversation and a model's stream as JSON, for what crosses a process: a run's transcript kept in the database,
and the rounds a worker asks the backend's model gateway for.

Every item is a dict with its `kind`, so a list of them reads back in order without guessing.
"""

from typing import Any

from .types import (
    AssistantRound,
    ConversationItem,
    Message,
    RoundState,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
)


class Codec:
    #: The kinds of the conversation's items.
    MESSAGE = "message"
    ASSISTANT = "assistant"
    TOOL_RESULT = "tool_result"
    ITEMS = (MESSAGE, ASSISTANT, TOOL_RESULT)

    # ── The conversation ─────────────────────────────────────────────

    @classmethod
    def dump_item(cls, item: ConversationItem) -> dict:
        if isinstance(item, Message):
            return {"kind": cls.MESSAGE, "role": item.role, "text": item.text}
        if isinstance(item, AssistantRound):
            return {
                "kind": cls.ASSISTANT,
                "text": item.text,
                "tool_calls": [cls.dump_call(call) for call in item.tool_calls],
                "state": item.state,
            }
        if isinstance(item, ToolResult):
            return {"kind": cls.TOOL_RESULT, "call_id": item.call_id, "name": item.name, "output": item.output}
        raise TypeError(f"Not a conversation item: {type(item).__name__}")

    @classmethod
    def load_item(cls, data: dict) -> ConversationItem:
        kind = data.get("kind")
        if kind == cls.MESSAGE:
            return Message(data["role"], data["text"])
        if kind == cls.ASSISTANT:
            calls = [cls.load_call(call) for call in data.get("tool_calls") or []]
            return AssistantRound(data.get("text") or "", calls, data.get("state"))
        if kind == cls.TOOL_RESULT:
            return ToolResult(data["call_id"], data["name"], data["output"])
        raise ValueError(f"Not a conversation item: {kind!r}")

    @classmethod
    def dump_conversation(cls, conversation: list[ConversationItem]) -> list[dict]:
        return [cls.dump_item(item) for item in conversation]

    @classmethod
    def load_conversation(cls, items: list[dict]) -> list[ConversationItem]:
        return [cls.load_item(item) for item in items]

    @staticmethod
    def dump_call(call: ToolCall) -> dict:
        return {"id": call.id, "name": call.name, "arguments": call.arguments, "raw_arguments": call.raw_arguments}

    @staticmethod
    def load_call(data: dict) -> ToolCall:
        return ToolCall(data["id"], data["name"], data.get("arguments"), data.get("raw_arguments") or "")

    @staticmethod
    def dump_tool(tool: ToolSpec) -> dict:
        return {"name": tool.name, "description": tool.description, "parameters": tool.parameters}

    @staticmethod
    def load_tool(data: dict) -> ToolSpec:
        return ToolSpec(data["name"], data.get("description") or "", data.get("parameters") or {})

    # ── A model's stream ─────────────────────────────────────────────

    @classmethod
    def dump_event(cls, event: StreamEvent) -> dict:
        if isinstance(event, TextDelta):
            return {"kind": "text", "text": event.text}
        if isinstance(event, ToolCall):
            return {"kind": "tool_call", **cls.dump_call(event)}
        if isinstance(event, RoundState):
            return {"kind": "state", "data": event.data}
        if isinstance(event, Usage):
            return {
                "kind": "usage",
                "prompt_tokens": event.prompt_tokens,
                "completion_tokens": event.completion_tokens,
                "reasoning_tokens": event.reasoning_tokens,
                "cached_tokens": event.cached_tokens,
                "co2_grams": event.co2_grams,
            }
        raise TypeError(f"Not a stream event: {type(event).__name__}")

    @classmethod
    def load_event(cls, data: dict) -> StreamEvent:
        kind = data.get("kind")
        if kind == "text":
            return TextDelta(data["text"])
        if kind == "tool_call":
            return cls.load_call(data)
        if kind == "state":
            return RoundState(data.get("data"))
        if kind == "usage":
            fields: dict[str, Any] = {key: data.get(key) for key in Usage.__dataclass_fields__}
            return Usage(**{key: value for key, value in fields.items() if value is not None})
        raise ValueError(f"Not a stream event: {kind!r}")


__all__ = ["Codec"]
