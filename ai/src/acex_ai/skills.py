"""Skills: knowledge or instructions an AI loads when a task needs them (the Agent Skills standard).

The AI is told only each skill's name and description (`SkillTool.catalog`), and reads a skill's instructions by
calling `load_skill`, so the context stays small however large the library grows.
"""

import json
from dataclasses import dataclass

from .events import ToolCallEvent
from .tools import LocalTool
from .types import ToolCall, ToolResult, ToolSpec


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    #: What the skill does and when to use it: all the AI sees until it loads the skill.
    description: str
    #: What the AI reads when it loads it, in Markdown.
    instructions: str


class SkillTool(LocalTool):
    """`load_skill`: gives the instructions of one of the skills the AI has."""

    NAME = "load_skill"

    def __init__(self, skills: list[Skill]):
        self.skills = {skill.name: skill for skill in skills}
        self.spec = ToolSpec(
            name=self.NAME,
            description=(
                "Read the instructions of one of your skills (listed under SKILLS in your instructions). Load a "
                "skill before doing the work it covers, and follow what it says."
            ),
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string", "enum": sorted(self.skills), "description": "The skill."}},
                "required": ["name"],
            },
        )

    def catalog(self) -> str | None:
        """What the AI is told of its skills: each one's name and description. None without skills."""
        if not self.skills:
            return None
        lines = "\n".join(f"- {skill.name}: {skill.description}" for skill in self.skills.values())
        return (
            "SKILLS\n======\n\n"
            "Your organization has given you these skills. When a task matches a skill's description, call "
            f"`{self.NAME}` with its name and follow its instructions before you do the work.\n\n{lines}"
        )

    async def run(self, call: ToolCall):
        name = call.arguments.get("name")
        skill = self.skills.get(name) if isinstance(name, str) else None
        if skill is None:
            known = ", ".join(sorted(self.skills)) or "none"
            error = f"You have no skill named {name!r}. Your skills: {known}."
            yield ToolCallEvent(call.name, "error", error)
            yield ToolResult(call.id, call.name, json.dumps({"error": error}))
            return
        yield ToolCallEvent(call.name, "ok")
        yield ToolResult(call.id, call.name, json.dumps({"name": skill.name, "instructions": skill.instructions}))


__all__ = ["Skill", "SkillTool"]
