"""`load_skill`: the instructions of one of the skills an AI has, and the catalog of them it is told."""

import asyncio
import json

from acex_ai.events import ToolCallEvent
from acex_ai.skills import Skill, SkillTool
from acex_ai.types import ToolCall, ToolResult

TOOL = SkillTool([Skill("uplink-check", "How to check uplinks.", "1. List the nodes.")])


class TestLoadSkill:
    @classmethod
    def call(cls, arguments) -> list:
        return asyncio.run(cls.collect(TOOL.run(ToolCall("c1", "load_skill", arguments, json.dumps(arguments)))))

    @staticmethod
    async def collect(stream) -> list:
        return [item async for item in stream]

    def test_give_the_instructions_of_a_skill(self):
        event, result = self.call({"name": "uplink-check"})
        assert event == ToolCallEvent("load_skill", "ok")
        assert result == ToolResult(
            "c1", "load_skill", json.dumps({"name": "uplink-check", "instructions": "1. List the nodes."})
        )

    def test_say_which_skills_there_are_for_one_it_does_not_have(self):
        event, result = self.call({"name": "naming"})
        assert event.status == "error" and "Your skills: uplink-check" in json.loads(result.output)["error"]

    def test_offer_only_the_skills_it_has(self):
        assert TOOL.spec.parameters["properties"]["name"]["enum"] == ["uplink-check"]


class TestTheCatalog:
    def test_list_each_skill_by_name_and_description(self):
        catalog = TOOL.catalog()
        assert catalog.startswith("SKILLS") and "- uplink-check: How to check uplinks." in catalog

    def test_be_none_without_skills(self):
        assert SkillTool([]).catalog() is None
