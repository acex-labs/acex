"""Runs of AI agents: a state machine the backend keeps, a step at a time.

A run is an orchestrated job, and each step a short job under it: a worker asks for the step (`step`), asks the model
gateway for its round (`prepare_round`, `stream_round`), calls the tools as the agent, writes what happened to the
transcript (`append`) and reports the job with where the tool loop stands. When the step's job has finished, the
backend decides what comes next (`finished`): the next step, the end, or a stop when a budget has run out. A worker
that dies loses at most a step, and cancelling and the budgets are checked between steps.

The model sees only the run's transcript as it is stored, so what the transcript shows is what the model was given.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version

from acex.ai_agents.delivery import ReportDelivery
from acex.ai_agents.manager import AIAgentManager, IdentityError
from acex.ai_agents.skills import AISkillManager
from acex.ai_agents.transcript import Transcript, TranscriptInvalid
from acex.jobs import JobConflict, JobManager, JobPublishError
from acex.jobs.types import AGENT_RUN, AGENT_STEP
from acex.models.ai_agent import AIAgent
from acex.models.ai_run import AIRun
from acex.models.job import Job
from acex.notifications import DestinationInvalid
from acex.settings.ai_ops import AIChainLevel, AIOpsSettings
from acex.settings.sections import NotificationSettings
from acex_ai.codec import Codec
from acex_ai.skills import SkillTool
from acex_ai.types import Message, Turn, Usage
from acex_devkit.models.ai_agent import AIAgentResponse
from acex_devkit.models.ai_run import (
    LIVE_RUN_STATES,
    WORKER_EVENT_KINDS,
    AgentEventIn,
    AgentEvents,
    AgentLoopState,
    AgentRound,
    AgentRunJob,
    AgentStep,
    AgentStepJob,
    AgentStepResult,
    AIRunDetail,
    AIRunEventKind,
    AIRunResponse,
    AIRunState,
)
from acex_devkit.models.ai_run import AIRunEvent as AIRunEventResponse
from acex_devkit.models.ai_skill import AgentSkill
from acex_devkit.models.job import JobResponse, JobState
from acex_devkit.models.pagination import PaginatedResponse
from sqlalchemy import func
from sqlmodel import col, select

logger = logging.getLogger("acex.ai_agents")


class AIRunNotFound(LookupError):
    pass


class AIRunConflict(RuntimeError):
    """The run, or its agent, is not in a state that allows this."""


class AIRunInvalid(ValueError):
    """What a worker sent does not fit the run."""


class AIRunUnavailable(RuntimeError):
    """No AI provider is configured, or the agent cannot log in."""


@dataclass(slots=True)
class PreparedRound:
    """A round the gateway has checked and is ready to stream."""

    run_id: int
    step: int
    session: object
    turn: Turn


class AIRuns:
    #: How often a follower of a run looks for new entries, and how long it stays silent before a keep-alive.
    POLL_SECONDS = 1.0
    KEEPALIVE_SECONDS = 15.0
    #: How a finished run leaves the job it ran under.
    JOB_STATES = {
        AIRunState.succeeded: JobState.succeeded,
        AIRunState.failed: JobState.failed,
        AIRunState.stopped: JobState.failed,
        AIRunState.cancelled: JobState.cancelled,
    }
    #: The loop's state, by its field in `AgentLoopState` and its column on `ai_run`.
    LOOP = {name: f"loop_{name}" for name in AgentLoopState.model_fields}

    def __init__(
        self,
        db,
        jobs: JobManager,
        agents: AIAgentManager,
        skills: AISkillManager,
        ai: Callable[[], object | None],
        settings: AIOpsSettings,
        notifications=None,
        notification_settings: NotificationSettings | None = None,
    ):
        """
        Args:
            ai: Gives the AIOpsManager, or None while no AI provider is configured.
            notifications: The NotificationManager the runs' reports are sent through; without it they go nowhere.
        """
        self.db = db
        self.jobs = jobs
        self.agents = agents
        self.skills = skills
        self.ai = ai
        self.settings = settings
        web_url = notification_settings.web_url if notification_settings is not None else None
        self.delivery = ReportDelivery(db, notifications, web_url)
        #: Told the id of each run that has ended, however it ended.
        self.on_ended: list[Callable[[int], None]] = []
        #: Gives the ticket a run is a turn on, if any: such a run ends with `finish_ticket` instead of `report`.
        self.ticket_of: Callable[[int], str | None] = self.no_ticket
        jobs.on_finished.append(self.finished)

    # ------------------------------------------------------------------
    # People: start, follow, cancel
    # ------------------------------------------------------------------

    def start(
        self,
        agent_id: int,
        task: str,
        started_by: str,
        destination_ids: list[int] | None = None,
        max_rounds: int | None = None,
        made: Callable[[int], None] | None = None,
        trigger: str = "manual",
    ) -> AIRunDetail:
        """Start a run of the agent on `task`. Its first step is queued at once. Its report goes to the agent's
        notification destinations, or to `destination_ids` when given. `max_rounds` lowers the agent's rounds for
        this run; `made` is told the run's id once it is kept, before its first step is queued. `trigger` says what
        started it."""
        ai = self.available()
        agent = self.agents.get(agent_id)
        if not agent.enabled:
            raise AIRunConflict(f"The agent {agent.name!r} is disabled.")
        try:
            self.delivery.check(destination_ids)
        except DestinationInvalid as exc:
            raise AIRunInvalid(str(exc)) from exc
        most_rounds, max_tokens, max_seconds = self.limits(agent)
        max_rounds = min(max_rounds, most_rounds) if max_rounds is not None else most_rounds
        now = datetime.now(UTC)
        with self.session() as session:
            run = AIRun(
                agent_id=agent.id,
                agent_name=agent.name,
                revision=agent.revision,
                acex_version=self.acex_version(),
                started_by=started_by,
                trigger=trigger,
                task=task,
                state=AIRunState.queued,
                step=1,
                max_rounds=max_rounds,
                max_tokens=max_tokens,
                created_at=now,
                deadline=now + timedelta(seconds=max_seconds),
            )
            session.add(run)
            session.commit()
            session.refresh(run)
            run_id = run.id
        job = self.jobs.open(AGENT_RUN.name, AgentRunJob(run_id=run_id), created_by=started_by)
        with self.session() as session:
            run = session.get(AIRun, run_id)
            run.job_id = job.id
            catalog = SkillTool(self.skills.for_agent(agent.id)).catalog()
            prompts = ai.prompts.agent(agent.system_prompt, catalog)
            items = [*(Message("system", p) for p in prompts), Message("user", task)]
            Transcript.write(session, run, [*map(self.entry, items), self.state_event(AIRunState.queued)])
            self.delivery.choose(session, run_id, agent, destination_ids)
            session.add(run)
            session.commit()
        if made is not None:
            made(run_id)
        self.enqueue(run_id, 1, started_by, job.id)
        return self.get(run_id)

    def cancel(self, run_id: int, cancelled_by: str) -> AIRunDetail:
        with self.locked(run_id) as (session, run):
            if run.state not in LIVE_RUN_STATES:
                raise AIRunConflict(f"Run {run_id} is {run.state}; there is nothing to cancel.")
            self.end(session, run, AIRunState.cancelled, f"Cancelled by {cancelled_by}.")
            job_id = run.job_id
        if job_id is not None:
            try:
                self.jobs.cancel(job_id, cancelled_by=cancelled_by)
            except JobConflict:
                pass  # its last step finished meanwhile
        self.ended(run_id)
        return self.get(run_id)

    def page(
        self, agent_id: int | None = None, state: AIRunState | None = None, limit: int = 50, offset: int = 0
    ) -> PaginatedResponse[AIRunResponse]:
        """Runs, the latest first."""
        with self.session() as session:
            query = select(AIRun)
            if agent_id is not None:
                query = query.where(AIRun.agent_id == agent_id)
            if state is not None:
                query = query.where(AIRun.state == state)
            total = session.exec(select(func.count()).select_from(query.subquery())).one()
            rows = session.exec(query.order_by(col(AIRun.id).desc()).offset(offset).limit(limit)).all()
            self.settle_cancelled(session, rows)
            return PaginatedResponse(
                items=[self.response(row) for row in rows], total=total, limit=limit, offset=offset
            )

    def get(self, run_id: int) -> AIRunDetail:
        with self.session() as session:
            run = self.row(session, run_id)
            self.settle_cancelled(session, [run])
            return AIRunDetail(
                **self.response(run).model_dump(),
                report=Transcript.report(session, run),
                entities=Transcript.entities(session, run_id),
                deliveries=self.delivery.deliveries(run_id),
            )

    def events(self, run_id: int, after: int = 0, limit: int = 500) -> list[AIRunEventResponse]:
        """The transcript's entries after `after`, in order."""
        with self.session() as session:
            return Transcript.entries(session, self.row(session, run_id), after, limit)

    async def follow(self, run_id: int, after: int = 0) -> AsyncIterator[str]:
        """The transcript as server-sent events, from after `after` and on as entries are written, until the run has
        ended. Read from the database, so whichever API process or worker writes them, every follower sees them."""
        silent = 0.0
        while True:
            entries, state = await asyncio.to_thread(self.since, run_id, after)
            for entry in entries:
                yield f"id: {entry.seq}\ndata: {entry.model_dump_json()}\n\n"
                after = entry.seq
            if not entries and state not in LIVE_RUN_STATES:
                return
            silent = 0.0 if entries else silent + self.POLL_SECONDS
            if silent >= self.KEEPALIVE_SECONDS:
                silent = 0.0
                yield ": keep-alive\n\n"
            await asyncio.sleep(self.POLL_SECONDS)

    def since(self, run_id: int, after: int) -> tuple[list[AIRunEventResponse], AIRunState]:
        with self.session() as session:
            run = self.row(session, run_id)
            self.settle_cancelled(session, [run])
            return Transcript.entries(session, run, after), run.state

    # ------------------------------------------------------------------
    # Workers: a step, its round, its transcript
    # ------------------------------------------------------------------

    async def step(self, run_id: int, step: int) -> AgentStep:
        """What a worker runs `step` with. The first step a worker asks for sets the run running."""
        with self.locked(run_id) as (session, run):
            self.check_step(run, step)
            if run.state == AIRunState.queued:
                run.state, run.started_at = AIRunState.running, datetime.now(UTC)
                Transcript.write(session, run, [self.state_event(AIRunState.running)])
            agent = self.agent_of(session, run)
            conversation = [Codec.dump_item(item) for item in Transcript.conversation(session, run_id)]
            agent_id, agent_name = agent.id, agent.name
            loop_state, max_rounds = self.loop_state(run), run.max_rounds
        skills = [
            AgentSkill(name=s.name, description=s.description, instructions=s.instructions)
            for s in self.skills.for_agent(agent_id)
        ]
        try:
            token = await self.agents.token(agent_id)
        except IdentityError as exc:
            raise AIRunUnavailable(f"The agent {agent_name!r} cannot log in: {exc}") from exc
        return AgentStep(
            run_id=run_id,
            step=step,
            agent_name=agent_name,
            conversation=conversation,
            loop_state=loop_state,
            max_rounds=max_rounds,
            max_output_tokens=self.settings.agent_limits.max_output_tokens,
            access_token=token,
            mcp_server_url=self.settings.mcp_server_url,
            skills=skills,
            ticket_id=self.ticket_of(run_id),
        )

    def append(self, run_id: int, events: AgentEvents) -> None:
        """Entries of the transcript from the worker running the step."""
        for event in events.events:
            if event.kind not in WORKER_EVENT_KINDS:
                raise AIRunInvalid(f"A worker does not write {event.kind} entries.")
        with self.locked(run_id) as (session, run):
            self.check_step(run, events.step)
            try:
                Transcript.write(session, run, events.events)
            except TranscriptInvalid as exc:
                raise AIRunInvalid(str(exc)) from exc

    def prepare_round(self, run_id: int, request: AgentRound) -> PreparedRound:
        """Check a worker's request for a round and make it ready: the run's conversation, to the model the run is
        on, or along the agent's chain for its first round."""
        ai = self.available()
        with self.locked(run_id) as (session, run):
            self.check_step(run, request.step)
            if run.state != AIRunState.running:
                raise AIRunConflict(f"Run {run_id} is {run.state}, not running.")
            agent = self.agent_of(session, run)
            chain = self.agents.chain(session, agent.id)
            levels = [AIChainLevel(**level.model_dump()) for level in chain] or self.settings.chain_for("agent")
            answered = self.answered(run, levels)
            conversation = Transcript.conversation(session, run_id)
            task = f"agent {agent.name}"
        turn = Turn(
            model="",
            conversation=conversation,
            tools=[Codec.load_tool(tool) for tool in request.tools],
            tool_choice=request.tool_choice,
            max_tokens=request.max_tokens,
        )
        return PreparedRound(run_id, request.step, ai.router.session_over(task, levels, answered), turn)

    async def stream_round(self, prepared: PreparedRound) -> AsyncIterator[str]:
        """The round as lines of JSON (`acex_ai.codec.Codec` events), and an `error` line if the model failed. What
        the round used is added to the run, and the model that answered its first round is kept."""
        usage = Usage()
        try:
            async for event in prepared.session.stream(prepared.turn):
                if isinstance(event, Usage):
                    usage.add(event)
                yield json.dumps(Codec.dump_event(event)) + "\n"
        except Exception as exc:
            logger.warning(f"[AI] run {prepared.run_id} step {prepared.step}: the model failed: {exc}")
            yield json.dumps({"kind": "error", "message": str(exc)}) + "\n"
        finally:
            await asyncio.to_thread(self.record_round, prepared, usage)

    def record_round(self, prepared: PreparedRound, usage: Usage) -> None:
        target = prepared.session.target
        with self.locked(prepared.run_id) as (session, run):
            run.rounds += 1
            if target is None:
                return
            level = target.level
            if run.provider is None:
                run.provider, run.model, run.reasoning_effort = level.provider, level.model, level.reasoning_effort
            run.prompt_tokens += usage.prompt_tokens
            run.completion_tokens += usage.completion_tokens
            ai = self.ai()
            cost, currency = ai.catalog.cost(level.provider, level.model, usage) if ai is not None else (None, None)
            if cost is not None:
                run.cost, run.currency = (run.cost or 0.0) + cost, currency
            data = {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "reasoning_tokens": usage.reasoning_tokens,
                "cached_tokens": usage.cached_tokens,
                "provider": level.provider,
                "model": level.model,
                "cost": cost,
                "currency": currency,
            }
            Transcript.write(session, run, [AgentEventIn(kind=AIRunEventKind.usage, data=data)], step=prepared.step)

    # ------------------------------------------------------------------
    # Between steps
    # ------------------------------------------------------------------

    def finished(self, job: JobResponse) -> None:
        """Listens for finished jobs: a step's moves its run on."""
        if job.type != AGENT_STEP.name:
            return
        ref = AgentStepJob.model_validate(job.data)
        ended, go_on = None, False
        with self.locked(ref.run_id, missing_ok=True) as (session, run):
            if run is None or run.state not in LIVE_RUN_STATES or run.step != ref.step:
                return
            if job.state == JobState.succeeded:
                self.keep_loop_state(run, AgentStepResult.model_validate(job.result).loop_state)
                outcome = self.outcome(run)
                if outcome is None:
                    run.step += 1
                    go_on = True
                else:
                    ended = self.end(session, run, *outcome)
            elif job.state == JobState.cancelled:
                ended = self.end(session, run, AIRunState.cancelled, "Its step was cancelled.")
            else:
                ended = self.end(session, run, AIRunState.failed, f"Step {ref.step} failed: {job.error or 'no reason'}")
            job_id, step, created_by = run.job_id, run.step, run.started_by
        if go_on:
            self.enqueue(ref.run_id, step, created_by, job_id)
        elif ended is not None:
            if job_id is not None:
                self.jobs.set_state(job_id, self.JOB_STATES[ended[0]], error=ended[1])
            self.delivery.send(ref.run_id)
            self.ended(ref.run_id)

    @staticmethod
    def no_ticket(run_id: int) -> None:
        """A run is a turn on no ticket while nothing keeps tickets."""
        return None

    def ended(self, run_id: int) -> None:
        """Tell those who listen that the run has ended. One that fails does not undo the end."""
        for listener in self.on_ended:
            try:
                listener(run_id)
            except Exception:
                logger.exception(f"Listener {listener!r} failed on the end of AI run {run_id}")

    def outcome(self, run: AIRun) -> tuple[AIRunState, str | None] | None:
        """How the run ends after its last step, or None when it goes on."""
        if run.summary is not None:
            return AIRunState.succeeded, None
        if run.loop_phase == "done":
            if run.loop_rounds >= run.max_rounds:
                return AIRunState.stopped, f"It used all of its {run.max_rounds} rounds without a report."
            return AIRunState.succeeded, None
        used = run.prompt_tokens + run.completion_tokens
        if run.max_tokens is not None and used >= run.max_tokens:
            return AIRunState.stopped, f"It used {used} tokens, of the {run.max_tokens} it may."
        if run.deadline is not None and datetime.now(UTC) >= Transcript.aware(run.deadline):
            return AIRunState.stopped, "It ran out of time."
        return None

    def end(self, session, run: AIRun, state: AIRunState, error: str | None) -> tuple[AIRunState, str | None]:
        run.state, run.error, run.finished_at = state, error, datetime.now(UTC)
        Transcript.write(session, run, [self.state_event(state, error)])
        return state, error

    def enqueue(self, run_id: int, step: int, created_by: str, job_id: int | None) -> None:
        """Queue the step's job. One that cannot be published is failed, which fails the run through `finished`."""
        try:
            self.jobs.enqueue(
                AGENT_STEP.name, AgentStepJob(run_id=run_id, step=step), created_by=created_by, parent_id=job_id
            )
        except JobPublishError:
            pass

    def settle_cancelled(self, session, runs: list[AIRun]) -> None:
        """A run whose job was cancelled from the jobs is cancelled too."""
        live = {run.job_id: run for run in runs if run.state in LIVE_RUN_STATES and run.job_id is not None}
        if not live:
            return
        cancelled = []
        for job in session.exec(select(Job).where(col(Job.id).in_(live), Job.state == JobState.cancelled)).all():
            run = live[job.id]
            self.end(session, run, AIRunState.cancelled, f"Cancelled by {job.cancelled_by or 'someone'}.")
            session.add(run)
            cancelled.append(run.id)
        session.commit()
        for run_id in cancelled:
            self.ended(run_id)

    # ------------------------------------------------------------------
    # The run's columns
    # ------------------------------------------------------------------

    def loop_state(self, run: AIRun) -> AgentLoopState | None:
        """Where the tool loop stood after the last step; None before the first."""
        if run.loop_phase is None:
            return None
        return AgentLoopState(**{name: getattr(run, column) for name, column in self.LOOP.items()})

    def keep_loop_state(self, run: AIRun, state: AgentLoopState) -> None:
        for name, column in self.LOOP.items():
            setattr(run, column, getattr(state, name))

    @staticmethod
    def answered(run: AIRun, levels: list[AIChainLevel]) -> AIChainLevel | None:
        """The level that answered the run's first round: as the chain has it, with its settings, or as the run
        recorded it when the chain has changed since."""
        if run.provider is None:
            return None
        same = [level for level in levels if (level.provider, level.model) == (run.provider, run.model)]
        if same:
            return same[0]
        return AIChainLevel(provider=run.provider, model=run.model, reasoning_effort=run.reasoning_effort)

    @staticmethod
    def entry(item: Message) -> AgentEventIn:
        data = Codec.dump_item(item)
        return AgentEventIn(kind=data.pop("kind"), data=data)

    @staticmethod
    def state_event(state: AIRunState, error: str | None = None) -> AgentEventIn:
        return AgentEventIn(kind=AIRunEventKind.state, data={"state": state, "error": error})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def available(self):
        ai = self.ai()
        if ai is None:
            raise AIRunUnavailable("No AI provider is configured: AI agents cannot run.")
        return ai

    def limits(self, agent: AIAgentResponse) -> tuple[int, int | None, int]:
        """The agent's limits within the installation's: rounds, tokens and seconds."""
        ceiling = self.settings.agent_limits
        tokens = [limit for limit in (agent.max_tokens, ceiling.max_tokens) if limit is not None]
        return (
            min(agent.max_rounds or ceiling.max_rounds, ceiling.max_rounds),
            min(tokens) if tokens else None,
            min(agent.max_seconds or ceiling.max_seconds, ceiling.max_seconds),
        )

    @staticmethod
    def agent_of(session, run: AIRun) -> AIAgent:
        agent = session.get(AIAgent, run.agent_id) if run.agent_id is not None else None
        if agent is None:
            raise AIRunConflict(f"The agent of run {run.id} has been deleted.")
        return agent

    @staticmethod
    def check_step(run: AIRun, step: int) -> None:
        if run.state not in LIVE_RUN_STATES:
            raise AIRunConflict(f"Run {run.id} is {run.state}.")
        if step != run.step:
            raise AIRunConflict(f"Run {run.id} is at step {run.step}, not {step}.")

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    @contextmanager
    def locked(self, run_id: int, missing_ok: bool = False) -> Iterator[tuple[object, AIRun | None]]:
        """The run's row, locked until the block ends, so that one caller at a time moves it on. What the block
        changes is committed when it ends; nothing is when it raises."""
        with self.session() as session:
            run = session.exec(select(AIRun).where(AIRun.id == run_id).with_for_update()).first()
            if run is None and not missing_ok:
                raise AIRunNotFound(f"No AI agent run {run_id}.")
            yield session, run
            if run is not None:
                session.add(run)
            session.commit()

    @staticmethod
    def row(session, run_id: int) -> AIRun:
        run = session.get(AIRun, run_id)
        if run is None:
            raise AIRunNotFound(f"No AI agent run {run_id}.")
        return run

    @staticmethod
    def response(run: AIRun) -> AIRunResponse:
        moments = {
            name: Transcript.aware(getattr(run, name))
            for name in ("created_at", "started_at", "finished_at", "deadline")
        }
        return AIRunResponse.model_validate({**run.model_dump(), **moments})

    @staticmethod
    def acex_version() -> str:
        try:
            return version("acex")
        except PackageNotFoundError:
            return "unknown"


__all__ = ["AIRunConflict", "AIRunInvalid", "AIRunNotFound", "AIRunUnavailable", "AIRuns"]
