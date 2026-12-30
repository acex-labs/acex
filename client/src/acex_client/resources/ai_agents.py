"""AI agents — `/ai_agents/*`: a persona, its own chain of models and the identity it acts in ACEX with."""

from __future__ import annotations

from acex_devkit.models.ai_agent import AIAgentCreate, AIAgentResponse, AIAgentUpdate, AIAgentVerification

from acex_client.resources.base import ActionMixin, Resource, action


class AIAgents(Resource, ActionMixin):
    """AI agents — `/ai_agents`. An agent logs in as a client of the identity provider; its secret is kept in the
    credential store and never returned."""

    path = "/ai_agents"

    @action("GET", "")
    def query(self) -> list[AIAgentResponse]: ...

    @action("GET", "{id}")
    def get(self, id: int) -> AIAgentResponse: ...

    @action("POST", "")
    def create(self, payload: AIAgentCreate) -> AIAgentResponse:
        """A name or client id another agent has raises AcexConflictError."""

    @action("PATCH", "{id}")
    def update(self, id: int, payload: AIAgentUpdate) -> AIAgentResponse:
        """Change the fields sent; send client_secret only to replace it."""

    @action("DELETE", "{id}")
    def delete(self, id: int) -> None: ...

    @action("POST", "{id}/verify")
    def verify(self, id: int) -> AIAgentVerification:
        """Log in as the agent and show what its token holds; `ok` and `error` say whether it works."""
