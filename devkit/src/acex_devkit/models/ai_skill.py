"""Skills of the AI: knowledge or instructions that an AI loads when a task needs them.

Skills follow the Agent Skills standard: a name, a description that says when the skill applies, and instructions in
Markdown (the body of a `SKILL.md`). An AI is told only each skill's name and description, and loads the instructions
with its `load_skill` tool when it needs them, so a large library costs little context.

Who has a skill is decided in ACE-X: the agents it is assigned to, or every AI (`all_ai`: every agent, the assistant
and the analysis of a configuration change).
"""

from typing import Literal

from pydantic import BaseModel, Field

from acex_devkit.models.base import AuthoredResponse, PersistedResponse

#: The Agent Skills standard's name: lowercase letters, digits and single hyphens, at most 64 characters.
SKILL_NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"

#: Where a skill is kept. `local`: written in ACE-X. Skills from git come later.
SkillSource = Literal["local"]


class AISkillBase(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=SKILL_NAME_PATTERN)
    #: What the skill does and when to use it: all an AI sees until it loads the skill.
    description: str = Field(min_length=1, max_length=1024)
    #: The instructions, in Markdown: what the AI reads when it loads the skill.
    instructions: str = ""
    #: Every AI has it: every agent, the assistant and the analysis.
    all_ai: bool = False
    #: The agents it is assigned to; with `all_ai`, every agent has it anyway.
    agent_ids: list[int] = []


class AISkillCreate(AISkillBase):
    pass


class AISkillUpdate(BaseModel):
    """Changes to a skill: only the fields sent are changed."""

    name: str | None = Field(None, min_length=1, max_length=64, pattern=SKILL_NAME_PATTERN)
    description: str | None = Field(None, min_length=1, max_length=1024)
    instructions: str | None = None
    all_ai: bool | None = None
    agent_ids: list[int] | None = None


class AISkillResponse(PersistedResponse, AISkillBase, AuthoredResponse):
    source: SkillSource = "local"
    #: Goes up each time the description or the instructions change.
    revision: int = 1


class AISkillImport(BaseModel):
    """A `SKILL.md`: YAML frontmatter with `name` and `description`, then the instructions. A skill of the same name
    gets the new description and instructions and keeps whom it is assigned to."""

    markdown: str = Field(min_length=1, max_length=200_000)


class AgentSkill(BaseModel):
    """A skill as an agent's run has it: what it is told, and what `load_skill` gives."""

    name: str
    description: str
    instructions: str


__all__ = [
    "SKILL_NAME_PATTERN",
    "AISkillBase",
    "AISkillCreate",
    "AISkillImport",
    "AISkillResponse",
    "AISkillUpdate",
    "AgentSkill",
    "SkillSource",
]
