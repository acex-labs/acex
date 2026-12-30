"""Runs of AI agents: starting one, following its transcript, and the worker's side of a step.

Runs are shared, as the agents are: whoever's token holds `ai.agents.runs.read` reads every run and its transcript,
which holds what the agent read with its own permissions. Who that is, is the identity provider's decision.
"""

from acex.ai_agents import AIAgentNotFound
from acex.ai_agents.runs import AIRunConflict, AIRunInvalid, AIRunNotFound, AIRunUnavailable
from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.models.ai_run import (
    AgentEvents,
    AgentRound,
    AgentStep,
    AIRunDetail,
    AIRunEvent,
    AIRunResponse,
    AIRunStart,
    AIRunState,
)
from acex_devkit.models.pagination import PaginatedResponse
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

_READ = Depends(_auth.require_permission("ai.agents.runs.read"))
_RUN = Depends(_auth.require_permission("ai.agents.run"))
#: What a worker does with a run's step. It hands out the agent's token, so it is for workers only.
_REPORT = Depends(_auth.require_permission("ai.agents.report"))


class AIRunRoutes:
    """The routes over the runs, each answering the manager's refusals with their status."""

    STATUS = {
        AIRunNotFound: status.HTTP_404_NOT_FOUND,
        AIAgentNotFound: status.HTTP_404_NOT_FOUND,
        AIRunConflict: status.HTTP_409_CONFLICT,
        AIRunInvalid: status.HTTP_422_UNPROCESSABLE_CONTENT,
        AIRunUnavailable: status.HTTP_503_SERVICE_UNAVAILABLE,
    }

    def __init__(self, runs):
        self.runs = runs

    # People

    async def start(
        self,
        id: int,
        payload: AIRunStart,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ) -> AIRunDetail:
        """Run the agent on a task now. The run is queued and goes on by itself; follow it with `/stream`."""
        return await self.answer(self.runs.start, id, payload.task, _auth.actor_of(user), payload.destination_ids)

    async def page(
        self,
        agent_id: int | None = None,
        state: AIRunState | None = None,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> PaginatedResponse[AIRunResponse]:
        """Runs, the latest first."""
        return await self.answer(self.runs.page, agent_id, state, limit, offset)

    async def get(self, run_id: int) -> AIRunDetail:
        """A run, with its report and the nodes, sites and regions it asked about."""
        return await self.answer(self.runs.get, run_id)

    async def events(
        self, run_id: int, after: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=1000)
    ) -> list[AIRunEvent]:
        """The run's transcript after entry `after`, in order."""
        return await self.answer(self.runs.events, run_id, after, limit)

    async def stream(
        self,
        run_id: int,
        after: int = Query(0, ge=0),
        last_event_id: int | None = Header(None),  # noqa: B008
    ) -> StreamingResponse:
        """The run's transcript as server-sent events, each entry once with its `seq` as the event's id, on as it is
        written until the run has ended. A follower that reconnects with `Last-Event-ID` goes on from there."""
        await self.answer(self.runs.get, run_id)
        start = max(after, last_event_id or 0)
        return StreamingResponse(self.runs.follow(run_id, start), media_type="text/event-stream")

    async def cancel(
        self,
        run_id: int,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ) -> AIRunDetail:
        """Stop a run between its steps; the step that is running is cancelled."""
        return await self.answer(self.runs.cancel, run_id, _auth.actor_of(user))

    # Workers

    async def step(self, run_id: int, step: int) -> AgentStep:
        """What a worker runs the step with: the conversation, where the tool loop stands, and the agent's token."""
        try:
            return await self.runs.step(run_id, step)
        except tuple(self.STATUS) as exc:
            raise HTTPException(status_code=self.STATUS[type(exc)], detail=str(exc)) from exc

    async def round(self, run_id: int, payload: AgentRound) -> StreamingResponse:
        """The model gateway: one round of the run's conversation, streamed as lines of JSON. Providers and their keys
        stay in the backend."""
        prepared = await self.answer(self.runs.prepare_round, run_id, payload)
        return StreamingResponse(self.runs.stream_round(prepared), media_type="application/x-ndjson")

    async def append(self, run_id: int, payload: AgentEvents) -> None:
        """Entries of the transcript, from the worker running the step."""
        await self.answer(self.runs.append, run_id, payload)

    async def answer(self, call, *args):
        try:
            return await run_in_threadpool(call, *args)
        except tuple(self.STATUS) as exc:
            raise HTTPException(status_code=self.STATUS[type(exc)], detail=str(exc)) from exc


def create_router(automation_engine):
    router = APIRouter(prefix=BASE_URL, tags=["AI agent runs"])
    routes = AIRunRoutes(automation_engine.ai_runs)
    router.add_api_route(
        "/ai_agents/{id}/runs",
        routes.start,
        methods=["POST"],
        response_model=AIRunDetail,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_RUN],
    )
    router.add_api_route(
        "/ai_runs", routes.page, methods=["GET"], response_model=PaginatedResponse[AIRunResponse], dependencies=[_READ]
    )
    router.add_api_route(
        "/ai_runs/{run_id}", routes.get, methods=["GET"], response_model=AIRunDetail, dependencies=[_READ]
    )
    router.add_api_route(
        "/ai_runs/{run_id}/events",
        routes.events,
        methods=["GET"],
        response_model=list[AIRunEvent],
        dependencies=[_READ],
    )
    router.add_api_route("/ai_runs/{run_id}/stream", routes.stream, methods=["GET"], dependencies=[_READ])
    router.add_api_route(
        "/ai_runs/{run_id}/cancel", routes.cancel, methods=["POST"], response_model=AIRunDetail, dependencies=[_RUN]
    )
    router.add_api_route(
        "/workers/ai_runs/{run_id}/steps/{step}",
        routes.step,
        methods=["GET"],
        response_model=AgentStep,
        dependencies=[_REPORT],
    )
    router.add_api_route("/workers/ai_runs/{run_id}/round", routes.round, methods=["POST"], dependencies=[_REPORT])
    router.add_api_route(
        "/workers/ai_runs/{run_id}/events",
        routes.append,
        methods=["POST"],
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[_REPORT],
    )
    return router
