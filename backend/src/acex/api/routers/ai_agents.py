"""AI agents: their persona, models, limits and the identity they act in ACEX with."""

from acex.ai_agents import AIAgentConflict, AIAgentInvalid, AIAgentNotFound
from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.models.ai_agent import AIAgentCreate, AIAgentResponse, AIAgentUpdate, AIAgentVerification
from fastapi import APIRouter, Depends, HTTPException, status

_READ = Depends(_auth.require_permission("ai.agents.read"))
_WRITE = Depends(_auth.require_permission("ai.agents.write"))


class AIAgentRoutes:
    """The routes over the agents, each answering the manager's refusals with their status."""

    STATUS = {
        AIAgentNotFound: status.HTTP_404_NOT_FOUND,
        AIAgentConflict: status.HTTP_409_CONFLICT,
        AIAgentInvalid: status.HTTP_422_UNPROCESSABLE_CONTENT,
    }

    def __init__(self, agents):
        self.agents = agents

    def list(self) -> list[AIAgentResponse]:
        """Every agent, by name."""
        return self.agents.list()

    def get(self, id: int) -> AIAgentResponse:
        return self.answer(self.agents.get, id)

    def create(self, payload: AIAgentCreate) -> AIAgentResponse:
        """Add an agent. Its client secret goes into the credential store, as an `oauth_client` credential the agent
        owns, and is never returned."""
        return self.answer(self.agents.create, payload)

    def update(self, id: int, payload: AIAgentUpdate) -> AIAgentResponse:
        """Change an agent. A new client id or secret clears the result of the last check of its identity."""
        return self.answer(self.agents.update, id, payload)

    def delete(self, id: int) -> None:
        """Delete an agent and the credential of its client."""
        self.answer(self.agents.delete, id)

    async def verify(self, id: int) -> AIAgentVerification:
        """Log in as the agent and check its token as the API checks any caller's. Answers 200 whether or not it works:
        `ok` and `error` say, and `roles` and `permissions` show what the identity provider gives the agent."""
        try:
            return await self.agents.verify(id)
        except AIAgentNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    def answer(self, call, *args):
        try:
            return call(*args)
        except tuple(self.STATUS) as exc:
            raise HTTPException(status_code=self.STATUS[type(exc)], detail=str(exc)) from exc


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/ai_agents", tags=["AI agents"])
    routes = AIAgentRoutes(automation_engine.ai_agents)
    router.add_api_route("", routes.list, methods=["GET"], response_model=list[AIAgentResponse], dependencies=[_READ])
    router.add_api_route(
        "",
        routes.create,
        methods=["POST"],
        response_model=AIAgentResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_WRITE],
    )
    router.add_api_route("/{id}", routes.get, methods=["GET"], response_model=AIAgentResponse, dependencies=[_READ])
    router.add_api_route(
        "/{id}", routes.update, methods=["PATCH"], response_model=AIAgentResponse, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/{id}", routes.delete, methods=["DELETE"], status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/{id}/verify", routes.verify, methods=["POST"], response_model=AIAgentVerification, dependencies=[_WRITE]
    )
    return router
