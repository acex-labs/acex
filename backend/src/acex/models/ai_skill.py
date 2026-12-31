from acex.models.ai_agent import AIAgent
from acex.models.authorship import Authored
from sqlalchemy import Column, ForeignKey, Integer, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class AISkill(SQLModel, Authored, table=True):
    """A skill: what an AI is told of it (its name and description) and what it reads when it loads it."""

    __tablename__ = "ai_skill"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    description: str = Field(sa_column=Column(Text, nullable=False))
    instructions: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    #: Every AI has it: every agent, the assistant and the analysis.
    all_ai: bool = False
    #: A `SkillSource`.
    source: str = "local"
    #: Goes up each time the description or the instructions change.
    revision: int = 1


class AISkillAgent(SQLModel, table=True):
    """A skill assigned to an agent."""

    __tablename__ = "ai_skill_agent"
    __table_args__ = (UniqueConstraint("skill_id", "agent_id", name="uq_ai_skill_agent"),)

    id: int | None = Field(default=None, primary_key=True)
    skill_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ai_skill.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    agent_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey(f"{AIAgent.__tablename__}.id", ondelete="CASCADE"), nullable=False, index=True
        )
    )


__all__ = ["AISkill", "AISkillAgent"]
