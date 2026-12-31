"""AI agents: a persona, its own chain of models and its own identity, configured in ACEX.

An agent acts in ACEX as an OAuth client of the identity provider: it logs in with its client id and secret (the client
credentials grant), and the roles the identity provider gives that client decide what it may do, as for any other
caller. ACEX keeps the secret in its credential store and never returns it.
"""

from datetime import datetime

from pydantic import BaseModel, Field

from acex_devkit.models.ai_ops import AiChainLevel
from acex_devkit.models.ai_run import Severity
from acex_devkit.models.base import AuthoredResponse, PersistedResponse


class AIAgentModel(AiChainLevel):
    """One level of an agent's chain of models, in the order they are tried."""

    #: "low", "medium", "high", ...: wins over what the provider's settings give the model.
    reasoning_effort: str | None = None


class AIAgentDestination(BaseModel):
    """A notification destination an agent's reports go to, and the least severity a report needs to be sent there."""

    destination_id: int
    #: `warning`: only reports with a warning or a critical finding. `ok` sends every report.
    min_severity: Severity = Severity.warning


class AIAgentBase(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    enabled: bool = True
    #: Who the agent is and how it works: its system prompt, in Markdown.
    system_prompt: str = ""
    #: Tried in order until one answers. Empty: the installation's chain for agents (`ACEX_AI_OPS_CHAINS__AGENT`, else
    #: the default chain).
    models: list[AIAgentModel] = []
    #: The most a run of the agent may take. None: no ceiling of the agent's own.
    max_rounds: int | None = Field(None, ge=1)
    max_tokens: int | None = Field(None, ge=1)
    max_seconds: int | None = Field(None, ge=1)
    #: The identity provider's client the agent logs in as.
    client_id: str = Field(min_length=1)
    #: Where its reports are sent, unless a task is given other destinations.
    destinations: list[AIAgentDestination] = []


class AIAgentCreate(AIAgentBase):
    #: The secret of the client, kept in the credential store.
    client_secret: str = Field(min_length=1)


class AIAgentUpdate(BaseModel):
    """Changes to an agent: only the fields sent are changed. `max_rounds`, `max_tokens` and `max_seconds` are cleared
    by sending null; the other fields keep their value when sent as null."""

    name: str | None = Field(None, min_length=1, max_length=64)
    description: str | None = None
    enabled: bool | None = None
    system_prompt: str | None = None
    models: list[AIAgentModel] | None = None
    max_rounds: int | None = Field(None, ge=1)
    max_tokens: int | None = Field(None, ge=1)
    max_seconds: int | None = Field(None, ge=1)
    client_id: str | None = Field(None, min_length=1)
    destinations: list[AIAgentDestination] | None = None
    #: Sent only to replace the secret.
    client_secret: str | None = Field(None, min_length=1)


class AIAgentResponse(PersistedResponse, AIAgentBase, AuthoredResponse):
    #: Goes up each time the system prompt changes; a run records the one it ran with.
    revision: int = 1
    #: When the identity was last checked and found to work, and why the last check failed.
    verified_at: datetime | None = None
    verification_error: str | None = None


class AIAgentVerification(BaseModel):
    """What checking an agent's identity found: whether it can log in and get a token the API accepts, and what that
    token holds. The roles are the identity provider's to give; ACEX only shows them."""

    ok: bool
    verified_at: datetime
    error: str | None = None
    #: The client the token was issued to; it has to be the agent's.
    azp: str | None = None
    roles: list[str] = []
    #: What the roles hold in ACEX.
    permissions: list[str] = []
    expires_in: int | None = None


__all__ = [
    "AIAgentBase",
    "AIAgentCreate",
    "AIAgentModel",
    "AIAgentResponse",
    "AIAgentUpdate",
    "AIAgentVerification",
]
