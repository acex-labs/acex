from datetime import datetime

from acex.models.authorship import Authored
from acex.models.notification import NotificationDestination
from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class AIAgent(SQLModel, Authored, table=True):
    """An AI agent: its persona, its chain of models, its limits and the client it logs in as."""

    __tablename__ = "ai_agent"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    description: str = ""
    enabled: bool = True
    system_prompt: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    #: Goes up each time the system prompt changes.
    revision: int = 1
    # Its chain of models is `AIAgentLevel`s.
    max_rounds: int | None = None
    max_tokens: int | None = None
    max_seconds: int | None = None
    #: Unique: a token names the agent by it (`azp`).
    client_id: str = Field(index=True, unique=True)
    #: The `oauth_client` credential that holds the secret. Not a foreign key, as for a git repository: the agent owns
    #: it and deletes it with itself.
    credential_id: int | None = None
    verified_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    verification_error: str | None = None


class AIAgentLevel(SQLModel, table=True):
    """One level of an agent's chain of models. The levels are tried by position, from 0."""

    __tablename__ = "ai_agent_model"
    __table_args__ = (UniqueConstraint("agent_id", "position", name="uq_ai_agent_model_position"),)

    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ai_agent.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    position: int
    provider: str
    model: str
    reasoning_effort: str | None = None


class AIAgentDestination(SQLModel, table=True):
    """A notification destination an agent's reports go to, from the least severity given."""

    __tablename__ = "ai_agent_destination"
    __table_args__ = (UniqueConstraint("agent_id", "destination_id", name="uq_ai_agent_destination"),)

    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(
        sa_column=Column(Integer, ForeignKey("ai_agent.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    destination_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey(f"{NotificationDestination.__tablename__}.id", ondelete="CASCADE"), nullable=False
        )
    )
    #: A `Severity`.
    min_severity: str


class AIOrganizationContext(SQLModel, Authored, table=True):
    """What the administrators tell every AI about the organization. One row, id 1."""

    __tablename__ = "ai_organization_context"

    id: int | None = Field(default=None, primary_key=True)
    text: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))


class AIChainLevelRecord(SQLModel, table=True):
    """One level of the chain of models chosen in ACE-X for one of its own AI tasks (`chat`, `analysis`), which
    overrides the environment's chain for it. The levels are tried by position, from 0. A task without levels uses the
    default."""

    __tablename__ = "ai_chain_level"
    __table_args__ = (UniqueConstraint("task", "position", name="uq_ai_chain_level_position"),)

    id: int | None = Field(default=None, primary_key=True)
    task: str = Field(index=True)
    position: int
    provider: str
    model: str


__all__ = ["AIAgent", "AIAgentDestination", "AIAgentLevel", "AIChainLevelRecord", "AIOrganizationContext"]
