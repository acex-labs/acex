"""What crosses a process as JSON reads back as it was: a run's transcript in the database, and the rounds of the
model gateway."""

import json

from acex_ai.codec import Codec
from acex_ai.types import AssistantRound, Message, RoundState, TextDelta, ToolCall, ToolResult, ToolSpec, Usage


def through_json(value):
    return json.loads(json.dumps(value))


class TestTheConversation:
    def should_read_back_every_kind_of_item(self):
        conversation = [
            Message("system", "You are an agent."),
            Message("user", "Check the uplinks."),
            AssistantRound("Looking.", [ToolCall("c1", "find_nodes", {"site": "sto"}, '{"site":"sto"}')], [{"r": 1}]),
            ToolResult("c1", "find_nodes", '{"nodes": []}'),
            AssistantRound("Nothing found.", []),
        ]
        stored = through_json(Codec.dump_conversation(conversation))
        assert [item["kind"] for item in stored] == ["message", "message", "assistant", "tool_result", "assistant"]
        assert Codec.load_conversation(stored) == conversation

    def should_keep_arguments_that_were_not_an_object(self):
        round = AssistantRound("", [ToolCall("c1", "x", None, "not json")])
        assert Codec.load_item(through_json(Codec.dump_item(round))) == round

    def should_read_back_a_tool(self):
        tool = ToolSpec("plan", "Plan.", {"type": "object"})
        assert Codec.load_tool(through_json(Codec.dump_tool(tool))) == tool


class TestAStream:
    def should_read_back_every_kind_of_event(self):
        events = [
            TextDelta("Hel"),
            ToolCall("c1", "plan", {"steps": []}, "{}"),
            RoundState([{"type": "reasoning"}]),
            Usage(10, 5, reasoning_tokens=2),
        ]
        assert [Codec.load_event(through_json(Codec.dump_event(e))) for e in events] == events
