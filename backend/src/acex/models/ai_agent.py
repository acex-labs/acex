from datetime import datetime

from acex.models.authorship import Authored
from sqlalchemy import JSON, Column, DateTime, Text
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
    #: `AIAgentModel`s as dicts, in the order they are tried.
    models: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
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


class AIOrganizationContext(SQLModel, Authored, table=True):
    """What the administrators tell every AI about the organization. One row, id 1."""

    __tablename__ = "ai_organization_context"

    id: int | None = Field(default=None, primary_key=True)
    text: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))


__all__ = ["AIAgent", "AIOrganizationContext"]
