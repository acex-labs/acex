"""The toolbox checks a call's arguments against the MCP tool's schema before sending it, so a model that mixes up
its tools is told plainly what the tool takes."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from acex_ai.events import ToolCallEvent
from acex_ai.tools import Toolbox
from acex_ai.types import ToolCall

SCHEMA = {
    "type": "object",
    "properties": {"node_id": {"type": "integer"}, "at": {}, "snapshot_id": {}, "section": {}},
    "required": ["node_id"],
}


class TestArguments:
    @staticmethod
    def toolbox(schema=SCHEMA):
        mcp = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(content=[SimpleNamespace(text="{}")])))
        tool = SimpleNamespace(name="get_observed_config", description="", input_schema=schema)
        return Toolbox((), mcp, [tool]), mcp

    @staticmethod
    def run(toolbox, arguments) -> list:
        return asyncio.run(TestArguments.collect(toolbox.run(ToolCall("c1", "get_observed_config", arguments, ""))))

    @staticmethod
    async def collect(stream) -> list:
        return [item async for item in stream]

    def test_name_the_arguments_it_does_not_take_and_those_it_does(self):
        toolbox, mcp = self.toolbox()
        event, result = self.run(toolbox, {"node_id": 31, "section": "et-0/0/48", "start": "-1d", "aggregate": "last"})
        assert event.status == "error" and not mcp.call_tool.called
        assert event.error == (
            "get_observed_config has no argument start or aggregate. "
            "It takes: node_id (required), at, snapshot_id, section. Call it again with only those."
        )
        assert event.error in result.output

    def test_name_a_required_argument_left_out(self):
        toolbox, _ = self.toolbox()
        [event, _] = self.run(toolbox, {"section": "et-0/0/48"})
        assert event.error.startswith("get_observed_config needs node_id. It takes:")

    def test_send_a_call_that_fits(self):
        toolbox, mcp = self.toolbox()
        items = self.run(toolbox, {"node_id": 31})
        mcp.call_tool.assert_awaited_once_with("get_observed_config", arguments={"node_id": 31})
        assert items[-2] == ToolCallEvent("get_observed_config", "ok")

    def test_leave_a_tool_that_takes_any_argument_to_itself(self):
        toolbox, mcp = self.toolbox({**SCHEMA, "additionalProperties": True})
        self.run(toolbox, {"node_id": 31, "anything": 1})
        assert mcp.call_tool.called

    def test_say_why_arguments_that_are_not_json_were_refused_and_what_was_sent(self):
        toolbox, mcp = self.toolbox()
        raw = '{"node_id": 31, "section": et-0/0/48}'
        items = asyncio.run(self.collect(toolbox.run(ToolCall("c1", "get_observed_config", None, raw))))
        event, result = items
        assert event.status == "error" and not mcp.call_tool.called
        assert "Expecting value: line 1 column 28" in event.error and f"You sent: {raw}" in event.error
        assert "double quotes" in result.output


class TestSchemas:
    """An optional enum, as pydantic writes it, sits behind anyOf and a $ref; some providers then send its value
    unquoted. The toolbox offers the schema with its $refs resolved."""

    SCHEMA = {
        "type": "object",
        "properties": {
            "metric": {"type": "string"},
            "aggregate": {"$ref": "#/$defs/Aggregate", "default": "mean"},
            "transform": {"anyOf": [{"$ref": "#/$defs/Transform"}, {"type": "null"}], "default": None},
        },
        "required": ["metric"],
        "$defs": {
            "Aggregate": {"enum": ["mean", "max"], "type": "string"},
            "Transform": {"enum": ["rate", "increase"], "type": "string"},
        },
    }

    def test_resolve_each_ref_and_drop_the_definitions(self):
        tool = SimpleNamespace(name="query_metrics", description="", input_schema=self.SCHEMA)
        [spec] = Toolbox((), mcp_tools=[tool]).specs
        assert "$defs" not in spec.parameters
        assert spec.parameters["properties"]["aggregate"] == {
            "enum": ["mean", "max"],
            "type": "string",
            "default": "mean",
        }
        assert spec.parameters["properties"]["transform"]["anyOf"][0] == {
            "enum": ["rate", "increase"],
            "type": "string",
        }

    def test_stop_following_a_model_that_refers_to_itself(self):
        schema = {
            "type": "object",
            "properties": {"node": {"$ref": "#/$defs/Node"}},
            "$defs": {"Node": {"type": "object", "properties": {"child": {"$ref": "#/$defs/Node"}}}},
        }
        tool = SimpleNamespace(name="tree", description="", input_schema=schema)
        [spec] = Toolbox((), mcp_tools=[tool]).specs
        assert "$ref" not in json.dumps(spec.parameters)
