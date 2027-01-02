"""Runs of AI agents: a state machine the backend keeps, a step at a time.

Run now queues the first step under the run's job. A worker asks for the step, gets the conversation and the agent's
own token, asks the backend's model gateway for the round, writes the transcript and reports where the tool loop
stands; the backend then queues the next step, ends the run after its report, or stops it when a budget has run out.
The model sees only the transcript as stored, and the run stays on the model that answered its first round.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from acex.ai_agents import AIAgentManager
from acex.ai_agents.runs import AIRunConflict, AIRunInvalid, AIRunNotFound, AIRuns, AIRunUnavailable
from acex.ai_agents.skills import AISkillManager
from acex.ai_agents.transcript import Transcript
from acex.ai_ops.errors import ProviderError
from acex.api import auth
from acex.api.routers import ai_runs as ai_runs_router
from acex.credentials.credential_manager import CredentialManager
from acex.jobs import JobManager
from acex.jobs.types import AGENT_RUN, AGENT_STEP
from acex.models.ai_run import AIRun
from acex.models.job import Job
from acex.models.notification import NotificationDelivery
from acex.notifications import NotificationManager
from acex.settings.sections import NotificationSettings
from acex_ai.loop import LoopState
from acex_ai.types import TextDelta, ToolCall, Usage
from acex_devkit.models.ai_agent import AIAgentCreate
from acex_devkit.models.ai_run import AgentEventIn, AgentEvents, AgentRound
from acex_devkit.models.ai_skill import AISkillCreate
from acex_devkit.models.job import JobState, JobUpdate
from acex_devkit.models.notification import DestinationCreate
from ai_ops_fakes import FakeAdapter, manager
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

ISSUER = "https://idp.example/realms/acex"
REPORT = {"summary": "All uplinks are up.", "severity": "ok", "findings": []}


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _Producer:
    configured = True

    def publish(self, job_type: str, job_id: int) -> None:
        pass


class _Lab:
    """The backend's side of runs, with fake providers p1 and p2, and an identity provider that gives the agent a
    token."""

    def __init__(self, p1: FakeAdapter | None = None, p2: FakeAdapter | None = None, **limits):
        self.db = _Db()
        self.jobs = JobManager(self.db, _Producer())
        credentials = CredentialManager(self.db, Fernet.generate_key().decode())
        settings = NotificationSettings(web_url="https://acex.example")
        self.notifications = NotificationManager(self.db, credentials, self.jobs, settings)
        idp = httpx.MockTransport(lambda request: httpx.Response(200, json={"access_token": "agent-token"}))
        self.ai = manager(p1=p1 or FakeAdapter(), p2=p2 or FakeAdapter(), mcp_server_url="http://mcp/mcp")
        self.ai.settings.agent_limits = self.ai.settings.agent_limits.model_copy(update=limits)
        self.agents = AIAgentManager(self.db, credentials, self.ai.settings, transport=idp)
        self.skills = AISkillManager(self.db)
        self.runs = AIRuns(
            self.db,
            self.jobs,
            self.agents,
            self.skills,
            lambda: self.ai,
            self.ai.settings,
            self.notifications,
            settings,
        )
        self.runs.POLL_SECONDS = 0

    def agent(self, **fields) -> int:
        body = {
            "name": "noc",
            "system_prompt": "You watch the network.",
            "models": [{"provider": "p1", "model": "m1"}, {"provider": "p2", "model": "m2"}],
            "client_id": "acex-agent-noc",
            "client_secret": "s3cret",
            **fields,
        }
        return self.agents.create(AIAgentCreate(**body)).id

    def start(self, task: str = "Check the uplinks.", **fields) -> int:
        return self.runs.start(self.agent(**fields), task, "alice").id

    def run(self, run_id: int) -> AIRun:
        with Session(self.db.engine) as session:
            return session.get(AIRun, run_id)

    def jobs_of(self, job_type: str) -> list[Job]:
        with Session(self.db.engine) as session:
            return session.exec(select(Job).where(Job.type == job_type).order_by(Job.id)).all()

    def round(self, run_id: int, step: int, **request) -> list[dict]:
        prepared = self.runs.prepare_round(run_id, AgentRound(step=step, **request))
        return asyncio.run(self.collect(self.runs.stream_round(prepared)))

    def work(self, step: int, loop_state: LoopState, events: list[tuple[str, dict]] = (), fail: str | None = None):
        """A worker runs the queued step: claims its job, writes the transcript and reports how it ended."""
        [job] = [job for job in self.jobs_of(AGENT_STEP.name) if job.data["step"] == step and job.state == "queued"]
        run_id = job.data["run_id"]
        self.jobs.update(job.id, JobUpdate(state=JobState.running), worker="w")
        if events:
            self.runs.append(run_id, AgentEvents(step=step, events=[AgentEventIn(kind=k, data=d) for k, d in events]))
        if fail is not None:
            self.jobs.update(job.id, JobUpdate(state=JobState.failed, error=fail), worker="w")
        else:
            result = {"loop_state": loop_state.dump()}
            self.jobs.update(job.id, JobUpdate(state=JobState.succeeded, result=result), worker="w")

    @staticmethod
    async def collect(stream) -> list:
        return [json.loads(line) if isinstance(line, str) and line.startswith("{") else line async for line in stream]


@pytest.fixture
def oidc(monkeypatch):
    auth.configure(ISSUER, "acex")
    monkeypatch.setattr(auth, "token_endpoint", lambda: f"{ISSUER}/protocol/openid-connect/token")
    monkeypatch.setattr(auth, "claims_of", lambda token: {"azp": "acex-agent-noc"})
    yield
    auth.configure(None)


@pytest.fixture
def lab(oidc):
    return _Lab()


def tools_phase(rounds: int) -> LoopState:
    return LoopState(phase="tools", rounds=rounds, used_tools=True)


class TestRunNow:
    def should_queue_the_first_step_under_the_runs_job(self, lab):
        run = lab.runs.get(lab.start())
        assert (run.state, run.step, run.started_by, run.agent_name, run.revision) == ("queued", 1, "alice", "noc", 1)
        [parent] = lab.jobs_of(AGENT_RUN.name)
        [step] = lab.jobs_of(AGENT_STEP.name)
        assert (step.parent_id, step.data, step.state) == (parent.id, {"run_id": run.id, "step": 1}, "queued")
        assert parent.state == "running"

    def should_start_the_transcript_with_who_the_agent_is_and_the_task(self, lab):
        run_id = lab.start()
        messages = [e.data for e in lab.runs.events(run_id) if e.kind == "message"]
        system = [m["text"] for m in messages if m["role"] == "system"]
        assert any("ACE-X" in text for text in system)
        assert "You watch the network." in system and any(text.startswith("RUNNING A TASK") for text in system)
        assert messages[-1] == {"role": "user", "text": "Check the uplinks."}

    def should_keep_the_agents_limits_within_the_installations(self, oidc):
        lab = _Lab(max_rounds=10, max_tokens=1000, max_seconds=600)
        run = lab.run(lab.start(max_rounds=50, max_tokens=500, max_seconds=60))
        assert (run.max_rounds, run.max_tokens) == (10, 500)
        assert Transcript.aware(run.deadline) - Transcript.aware(run.created_at) == timedelta(seconds=60)
        assert (lab.runs.get(run.id).max_rounds, lab.runs.get(run.id).max_tokens) == (10, 500)

    def should_refuse_a_disabled_agent(self, lab):
        with pytest.raises(AIRunConflict, match="disabled"):
            lab.start(enabled=False)

    def should_refuse_without_an_ai_provider(self, lab):
        lab.ai = None
        with pytest.raises(AIRunUnavailable):
            lab.start()


class TestAStep:
    def should_set_the_run_running_and_give_the_conversation_and_the_agents_token(self, lab):
        run_id = lab.start()
        step = asyncio.run(lab.runs.step(run_id, 1))
        assert lab.run(run_id).state == "running"
        assert (step.access_token, step.loop_state, step.mcp_server_url) == ("agent-token", None, "http://mcp/mcp")
        assert step.conversation[-1] == {"kind": "message", "role": "user", "text": "Check the uplinks."}

    def should_be_refused_for_any_other_step_than_the_runs(self, lab):
        run_id = lab.start()
        with pytest.raises(AIRunConflict, match="step 1, not 2"):
            asyncio.run(lab.runs.step(run_id, 2))

    def should_fail_when_the_agent_cannot_log_in(self, lab):
        run_id = lab.start()
        lab.agents.transport = httpx.MockTransport(lambda request: httpx.Response(401, json={"error": "bad"}))
        with pytest.raises(AIRunUnavailable, match="cannot log in"):
            asyncio.run(lab.runs.step(run_id, 1))


class TestTheGateway:
    def should_stream_the_round_and_keep_who_answered_and_what_it_used(self, oidc):
        call = ToolCall("c1", "get_node", {"node_id": 7}, '{"node_id": 7}')
        lab = _Lab(p1=FakeAdapter([TextDelta("Looking."), call, Usage(100, 20)]))
        run_id = lab.start()
        asyncio.run(lab.runs.step(run_id, 1))

        lines = lab.round(run_id, 1, tools=[{"name": "get_node", "description": "", "parameters": {}}])

        assert [line["kind"] for line in lines] == ["text", "tool_call", "usage"]
        run = lab.run(run_id)
        assert (run.provider, run.model, run.rounds, run.prompt_tokens, run.completion_tokens) == (
            "p1",
            "m1",
            1,
            100,
            20,
        )
        [usage] = [e.data for e in lab.runs.events(run_id) if e.kind == "usage"]
        assert (usage["provider"], usage["prompt_tokens"]) == ("p1", 100)

    def should_send_the_model_the_transcript_as_stored(self, oidc):
        p1 = FakeAdapter([TextDelta("ok")])
        lab = _Lab(p1=p1)
        run_id = lab.start()
        asyncio.run(lab.runs.step(run_id, 1))
        lab.round(run_id, 1)
        [turn] = p1.turns
        assert turn.conversation[-1].text == "Check the uplinks." and turn.conversation[0].role == "system"

    def should_stay_on_the_model_that_answered_the_first_round(self, oidc):
        p1 = FakeAdapter(ProviderError("down", "transient"))
        p2 = FakeAdapter([TextDelta("first")], [TextDelta("second")])
        lab = _Lab(p1=p1, p2=p2)
        run_id = lab.start()
        asyncio.run(lab.runs.step(run_id, 1))
        lab.round(run_id, 1)
        assert lab.run(run_id).provider == "p2"

        lab.work(1, tools_phase(1))
        asyncio.run(lab.runs.step(run_id, 2))
        lab.round(run_id, 2)
        assert len(p1.turns) == 1 and len(p2.turns) == 2

    def should_tell_the_worker_when_the_model_failed(self, oidc):
        lab = _Lab(p1=FakeAdapter(ProviderError("a", "transient")), p2=FakeAdapter(ProviderError("b", "transient")))
        run_id = lab.start()
        asyncio.run(lab.runs.step(run_id, 1))
        [line] = lab.round(run_id, 1)
        assert line["kind"] == "error" and lab.run(run_id).rounds == 1

    def should_refuse_a_run_that_is_not_running(self, lab):
        run_id = lab.start()
        with pytest.raises(AIRunConflict, match="queued, not running"):
            lab.runs.prepare_round(run_id, AgentRound(step=1))


class TestTheTranscript:
    def should_keep_the_report_on_the_run(self, lab):
        run_id = lab.start()
        warning = {
            "summary": "One uplink is down.",
            "severity": "warning",
            "findings": [{"title": "Gi1/0/1 down", "severity": "warning", "nodes": [7]}],
        }
        lab.runs.append(run_id, AgentEvents(step=1, events=[AgentEventIn(kind="report", data=warning)]))
        run = lab.runs.get(run_id)
        assert run.severity == "warning" and run.report.findings[0].nodes == [7]
        assert lab.runs.page(agent_id=None).items[0].summary == "One uplink is down."

    def should_name_what_the_tool_calls_asked_about(self, lab):
        run_id = lab.start()
        assistant = {
            "text": "",
            "tool_calls": [
                {"id": "c1", "name": "get_node", "arguments": {"node_id": 7}},
                {"id": "c2", "name": "find_nodes", "arguments": {"site": "sto-1", "region": "eu", "role": "core"}},
            ],
            "state": None,
        }
        lab.runs.append(run_id, AgentEvents(step=1, events=[AgentEventIn(kind="assistant", data=assistant)]))
        entities = {(e.kind, e.ref) for e in lab.runs.get(run_id).entities}
        assert entities == {("node", "7"), ("site", "sto-1"), ("region", "eu")}

    def should_read_back_an_answer_with_its_tool_calls_and_the_providers_state(self, lab):
        run_id = lab.start()
        assistant = {
            "text": "Looking.",
            "tool_calls": [
                {"id": "c1", "name": "get_node", "arguments": {"node_id": 7, "fields": ["os"]}, "raw_arguments": "{}"},
                {"id": "c2", "name": "broken", "arguments": None, "raw_arguments": "not json"},
            ],
            "state": [{"type": "reasoning", "encrypted_content": "abc"}],
        }
        result = {"call_id": "c1", "name": "get_node", "output": '{"hostname": "acc-1"}'}
        plan = {"goal": "Check uplinks", "steps": [{"description": "Find the uplinks", "tool": "find_nodes"}]}
        entries = [("assistant", assistant), ("tool_result", result), ("plan", plan)]
        lab.runs.append(run_id, AgentEvents(step=1, events=[AgentEventIn(kind=k, data=d) for k, d in entries]))

        read = [(e.kind, e.data) for e in lab.runs.events(run_id) if e.kind in ("assistant", "tool_result", "plan")]
        assert read == [("assistant", assistant), ("tool_result", result), ("plan", plan)]
        step = asyncio.run(lab.runs.step(run_id, 1))
        assert step.conversation[-2:] == [{"kind": "assistant", **assistant}, {"kind": "tool_result", **result}]

    def should_replace_a_report_made_before(self, lab):
        run_id = lab.start()
        first = {**REPORT, "findings": [{"title": "a", "severity": "info", "nodes": [1, 2]}]}
        for report in (first, REPORT):
            lab.runs.append(run_id, AgentEvents(step=1, events=[AgentEventIn(kind="report", data=report)]))
        assert lab.runs.get(run_id).report.model_dump(mode="json") == {**REPORT}

    def should_give_the_next_step_where_the_loop_stands(self, lab):
        run_id = lab.start()
        lab.work(1, LoopState(phase="closing", rounds=3, corrections=1, used_tools=True, answered=True))
        step = asyncio.run(lab.runs.step(run_id, 2))
        assert step.loop_state.model_dump() == {
            "phase": "closing",
            "rounds": 3,
            "corrections": 1,
            "used_tools": True,
            "closing_attempts": 0,
            "answered": True,
        }

    def should_refuse_what_only_the_backend_writes(self, lab):
        run_id = lab.start()
        with pytest.raises(AIRunInvalid):
            lab.runs.append(run_id, AgentEvents(step=1, events=[AgentEventIn(kind="usage", data={})]))

    def should_refuse_a_report_that_is_not_one(self, lab):
        run_id = lab.start()
        with pytest.raises(AIRunInvalid):
            lab.runs.append(run_id, AgentEvents(step=1, events=[AgentEventIn(kind="report", data={"summary": ""})]))

    def should_be_followed_until_the_run_has_ended(self, lab):
        run_id = lab.start()
        lab.work(1, tools_phase(1), [("report", REPORT)])
        frames = asyncio.run(_Lab.collect(lab.runs.follow(run_id)))
        entries = [json.loads(frame.split("data: ", 1)[1]) for frame in frames]
        assert [e["seq"] for e in entries] == list(range(1, len(entries) + 1))
        assert entries[-1]["kind"] == "state" and entries[-1]["data"]["state"] == "succeeded"
        assert frames[0].startswith("id: 1\n")


class TestBetweenSteps:
    def should_queue_the_next_step_while_the_loop_goes_on(self, lab):
        run_id = lab.start()
        lab.work(1, tools_phase(1))
        run = lab.run(run_id)
        assert (run.state, run.step, run.loop_phase, run.loop_rounds) == ("queued", 2, "tools", 1)
        assert [job.data["step"] for job in lab.jobs_of(AGENT_STEP.name)] == [1, 2]

    def should_end_the_run_after_its_report(self, lab):
        run_id = lab.start()
        lab.work(1, tools_phase(1), [("report", REPORT)])
        assert lab.run(run_id).state == "succeeded"
        [parent] = lab.jobs_of(AGENT_RUN.name)
        assert parent.state == "succeeded"

    def should_succeed_without_a_report_when_the_model_answered_in_prose(self, lab):
        run_id = lab.start()
        lab.work(1, LoopState(phase="done", rounds=1))
        run = lab.run(run_id)
        assert (run.state, run.summary) == ("succeeded", None)

    def should_stop_a_run_that_used_its_rounds_without_a_report(self, lab):
        run_id = lab.start(max_rounds=2)
        lab.work(1, LoopState(phase="done", rounds=2))
        run = lab.run(run_id)
        assert run.state == "stopped" and "2 rounds" in run.error
        [parent] = lab.jobs_of(AGENT_RUN.name)
        assert parent.state == "failed"

    def should_stop_a_run_that_used_its_tokens(self, lab):
        run_id = lab.start(max_tokens=100)
        with Session(lab.db.engine) as session:
            session.get(AIRun, run_id).prompt_tokens = 150
            session.commit()
        lab.work(1, tools_phase(1))
        assert lab.run(run_id).state == "stopped"

    def should_stop_a_run_that_ran_out_of_time(self, lab):
        run_id = lab.start()
        with Session(lab.db.engine) as session:
            session.get(AIRun, run_id).deadline = datetime.now(UTC) - timedelta(seconds=1)
            session.commit()
        lab.work(1, tools_phase(1))
        run = lab.run(run_id)
        assert (run.state, run.error) == ("stopped", "It ran out of time.")

    def should_fail_the_run_when_a_step_fails(self, lab):
        run_id = lab.start()
        lab.work(1, tools_phase(1), fail="MCP said no")
        run = lab.run(run_id)
        assert (run.state, run.error) == ("failed", "Step 1 failed: MCP said no")
        [parent] = lab.jobs_of(AGENT_RUN.name)
        assert (parent.state, parent.error) == ("failed", "Step 1 failed: MCP said no")


class TestCancelling:
    def should_stop_the_run_and_its_step(self, lab):
        run_id = lab.start()
        run = lab.runs.cancel(run_id, "bob")
        assert (run.state, run.error) == ("cancelled", "Cancelled by bob.")
        assert [job.state for job in lab.jobs_of(AGENT_STEP.name)] == ["cancelled"]
        with pytest.raises(AIRunConflict):
            asyncio.run(lab.runs.step(run_id, 1))

    def should_refuse_a_run_that_has_ended(self, lab):
        run_id = lab.start()
        lab.runs.cancel(run_id, "bob")
        with pytest.raises(AIRunConflict, match="nothing to cancel"):
            lab.runs.cancel(run_id, "bob")

    def should_follow_a_cancel_of_the_runs_job(self, lab):
        run_id = lab.start()
        lab.jobs.cancel(lab.run(run_id).job_id, cancelled_by="carol")
        run = lab.runs.get(run_id)
        assert (run.state, run.error) == ("cancelled", "Cancelled by carol.")


class TestWhoListensToRuns:
    """What the tickets take runs with: a lower budget, being told of the run before its step, and of its end."""

    def should_start_a_run_with_fewer_rounds_told_before_its_step_and_marked_with_its_trigger(self, lab):
        told = []
        run_id = lab.runs.start(lab.agent(), "Ticket 4", "alice", max_rounds=7, made=told.append, trigger="ticket").id
        run = lab.run(run_id)
        assert (run.max_rounds, run.trigger, told) == (7, "ticket", [run_id])

    def should_give_the_worker_the_ticket_a_run_is_a_turn_on(self, lab):
        run_id = lab.start()
        assert asyncio.run(lab.runs.step(run_id, 1)).ticket_id is None
        lab.runs.ticket_of = {run_id: "42"}.get
        with Session(lab.db.engine) as session:
            session.get(AIRun, run_id).state = "queued"
            session.commit()
        assert asyncio.run(lab.runs.step(run_id, 1)).ticket_id == "42"

    def should_tell_of_each_end_however_it_came(self, lab):
        ended = []
        lab.runs.on_ended.append(ended.append)
        agent = lab.agent()
        reported = lab.runs.start(agent, "t", "alice").id
        lab.work(1, tools_phase(1), [("report", REPORT)])
        cancelled, from_jobs = lab.runs.start(agent, "t", "alice").id, lab.runs.start(agent, "t", "alice").id
        lab.runs.cancel(cancelled, "bob")
        lab.jobs.cancel(lab.run(from_jobs).job_id, cancelled_by="carol")
        lab.runs.get(from_jobs)
        assert ended == [reported, cancelled, from_jobs]


class TestTheApi:
    @pytest.fixture
    def client(self, lab):
        app = FastAPI()
        app.include_router(ai_runs_router.create_router(SimpleNamespace(ai_runs=lab.runs)))
        app.dependency_overrides[auth.get_current_user] = lambda: {"preferred_username": "alice"}
        return TestClient(app)

    def should_start_list_read_and_cancel_a_run(self, client, lab):
        agent_id = lab.agent()
        started = client.post(f"/api/v1/ai_agents/{agent_id}/runs", json={"task": "Check the uplinks."})
        assert started.status_code == 201 and started.json()["started_by"] == "alice"
        run_id = started.json()["id"]
        page = client.get("/api/v1/ai_runs", params={"agent_id": agent_id}).json()
        assert (page["total"], page["items"][0]["id"]) == (1, run_id)
        assert client.get(f"/api/v1/ai_runs/{run_id}/events", params={"after": 1}).json()[0]["seq"] == 2
        assert client.post(f"/api/v1/ai_runs/{run_id}/cancel").json()["state"] == "cancelled"
        assert client.post(f"/api/v1/ai_runs/{run_id}/cancel").status_code == 409

    def should_answer_404_for_a_run_or_an_agent_that_is_not_there(self, client):
        assert client.get("/api/v1/ai_runs/99").status_code == 404
        assert client.post("/api/v1/ai_agents/99/runs", json={"task": "x"}).status_code == 404

    def should_answer_503_without_an_ai_provider(self, client, lab):
        agent_id = lab.agent()
        lab.ai = None
        assert client.post(f"/api/v1/ai_agents/{agent_id}/runs", json={"task": "x"}).status_code == 503

    def should_stream_the_transcript_of_a_run(self, client, lab):
        agent_id = lab.agent()
        run_id = client.post(f"/api/v1/ai_agents/{agent_id}/runs", json={"task": "x"}).json()["id"]
        client.post(f"/api/v1/ai_runs/{run_id}/cancel")
        response = client.get(f"/api/v1/ai_runs/{run_id}/stream", headers={"Last-Event-ID": "2"})
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.text.startswith("id: 3\n")

    def should_give_a_worker_the_step_take_its_transcript_and_stream_the_round(self, client, lab):
        lab.ai.router.endpoints.adapters["p1"].rounds.append([TextDelta("hi")])
        run_id = lab.start()
        assert client.get(f"/api/v1/workers/ai_runs/{run_id}/steps/1").json()["access_token"] == "agent-token"
        events = {"step": 1, "events": [{"kind": "plan", "data": {"goal": "g", "steps": []}}]}
        assert client.post(f"/api/v1/workers/ai_runs/{run_id}/events", json=events).status_code == 204
        response = client.post(f"/api/v1/workers/ai_runs/{run_id}/round", json={"step": 1})
        assert response.headers["content-type"].startswith("application/x-ndjson")
        assert json.loads(response.text.splitlines()[0]) == {"kind": "text", "text": "hi"}
        assert client.get(f"/api/v1/workers/ai_runs/{run_id}/steps/2").status_code == 409

    def should_need_the_runs_permissions(self):
        rules = {}
        for route in ai_runs_router.create_router(SimpleNamespace(ai_runs=None)).routes:
            for dependency in route.dependant.dependencies:
                name = getattr(dependency.call, "permission", None)
                if name:
                    rules[(next(iter(route.methods)), route.path)] = name
        assert set(rules.values()) == {"ai.agents.runs.read", "ai.agents.run", "ai.agents.report"}
        assert rules[("GET", "/api/v1/workers/ai_runs/{run_id}/steps/{step}")] == "ai.agents.report"


def test_a_run_that_is_not_there_is_not_found(lab):
    with pytest.raises(AIRunNotFound):
        lab.runs.get(1)


class TestWhereAReportGoes:
    WARNING = {
        "summary": "One uplink is down.",
        "severity": "warning",
        "findings": [{"title": "Gi1/0/1 down", "severity": "warning", "nodes": [7], "suggested_action": "Check it."}],
    }

    @staticmethod
    def destination(lab, name: str) -> int:
        body = DestinationCreate(name=name, kind="slack", url=f"https://hooks.slack.com/services/{name}")
        return lab.notifications.create(body).id

    @staticmethod
    def finish(lab, report: dict) -> None:
        lab.work(1, tools_phase(1), events=[("report", report)])

    @staticmethod
    def sent_to(lab, run_id: int) -> list[str]:
        return [delivery.destination_name for delivery in lab.runs.get(run_id).deliveries]

    def should_go_to_the_agents_destinations_its_severity_reaches(self, lab):
        warn, crit = self.destination(lab, "warn"), self.destination(lab, "crit")
        run_id = lab.start(
            destinations=[
                {"destination_id": warn, "min_severity": "warning"},
                {"destination_id": crit, "min_severity": "critical"},
            ]
        )
        self.finish(lab, self.WARNING)
        assert self.sent_to(lab, run_id) == ["warn"]

    def should_not_send_nothing_to_report_unless_told_to(self, lab):
        run_id = lab.start(destinations=[{"destination_id": self.destination(lab, "noc")}])
        self.finish(lab, REPORT)
        assert self.sent_to(lab, run_id) == []

    def should_go_to_the_destinations_chosen_for_the_task_whatever_its_severity(self, lab):
        chosen, agents = self.destination(lab, "chosen"), self.destination(lab, "agents")
        agent_id = lab.agent(destinations=[{"destination_id": agents, "min_severity": "ok"}])
        run_id = lab.runs.start(agent_id, "Check the uplinks.", "alice", destination_ids=[chosen]).id
        self.finish(lab, REPORT)
        assert self.sent_to(lab, run_id) == ["chosen"]

    def should_go_nowhere_when_the_task_is_given_no_destination(self, lab):
        agent_id = lab.agent(destinations=[{"destination_id": self.destination(lab, "noc"), "min_severity": "ok"}])
        run_id = lab.runs.start(agent_id, "Check the uplinks.", "alice", destination_ids=[]).id
        self.finish(lab, REPORT)
        assert self.sent_to(lab, run_id) == []

    def should_refuse_a_destination_that_does_not_exist(self, lab):
        with pytest.raises(AIRunInvalid, match="id 99"):
            lab.runs.start(lab.agent(), "Check the uplinks.", "alice", destination_ids=[99])

    def should_say_what_it_found_and_link_to_the_task(self, lab):
        run_id = lab.start(destinations=[{"destination_id": self.destination(lab, "noc")}])
        self.finish(lab, self.WARNING)
        [delivery] = lab.runs.get(run_id).deliveries
        with Session(lab.db.engine) as session:
            message = json.loads(session.get(NotificationDelivery, delivery.id).body)
        assert message["blocks"][0]["text"]["text"] == "noc: Warning · 1 finding"
        assert "`node 7`" in message["blocks"][4]["text"]["text"]
        assert message["blocks"][-1]["elements"][0]["url"] == f"https://acex.example/autopilot/tasks/{run_id}"


class TestSkills:
    @staticmethod
    def skill(lab, name: str, **fields) -> int:
        body = AISkillCreate(name=name, description=f"How to do {name}.", instructions=f"Do {name} well.", **fields)
        return lab.skills.create(body).id

    @staticmethod
    def system(lab, run_id: int) -> str:
        return "\n".join(
            e.data["text"] for e in lab.runs.events(run_id) if e.kind == "message" and e.data["role"] == "system"
        )

    def should_tell_the_agent_the_name_and_description_of_its_skills(self, lab):
        agent_id = lab.agent()
        self.skill(lab, "uplink-check", agent_ids=[agent_id])
        self.skill(lab, "naming", all_ai=True)
        self.skill(lab, "someone-elses")
        run_id = lab.runs.start(agent_id, "Check the uplinks.", "alice").id
        system = self.system(lab, run_id)
        assert "- naming: How to do naming." in system and "- uplink-check: How to do uplink-check." in system
        assert "someone-elses" not in system and "Do uplink-check well." not in system

    def should_give_the_worker_the_instructions_of_the_agents_skills(self, lab):
        agent_id = lab.agent()
        self.skill(lab, "uplink-check", agent_ids=[agent_id])
        run_id = lab.runs.start(agent_id, "Check the uplinks.", "alice").id
        step = asyncio.run(lab.runs.step(run_id, 1))
        assert [(s.name, s.instructions) for s in step.skills] == [("uplink-check", "Do uplink-check well.")]

    def should_say_nothing_of_skills_to_an_agent_without_any(self, lab):
        run_id = lab.start()
        assert "SKILLS" not in self.system(lab, run_id)
        assert asyncio.run(lab.runs.step(run_id, 1)).skills == []
