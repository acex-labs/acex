"""A step of an AI agent's run: one round through the backend's gateway, the tool calls it made as the agent, and the
entries it adds to the run's transcript, in the order they happened."""

from types import SimpleNamespace

import pytest
from acex_devkit.models.ai_run import AgentStep
from acex_worker.handlers.ai_agent_step import HandleAgentStep
from acex_worker.registry import HANDLERS

TASK = {"kind": "message", "role": "user", "text": "Check the core switches."}


def step(**changes) -> AgentStep:
    fields = {
        "run_id": 3,
        "step": 1,
        "agent_name": "noc",
        "conversation": [{"kind": "message", "role": "system", "text": "You are the NOC."}, TASK],
        "max_rounds": 25,
        "access_token": "agent-token",
        "mcp_server_url": "http://mcp:8000/mcp",
    }
    return AgentStep(**{**fields, **changes})


def calls(*calls) -> list[dict]:
    """A round in which the model made these tool calls: (name, arguments)."""
    return [
        {"kind": "tool_call", "id": f"c{i}", "name": name, "arguments": arguments, "raw_arguments": ""}
        for i, (name, arguments) in enumerate(calls)
    ] + [{"kind": "usage", "prompt_tokens": 10, "completion_tokens": 5}]


class FakeAIRuns:
    """The backend's `/workers/ai_runs`, as `client.workers.ai_runs` reaches it."""

    def __init__(self, step: AgentStep, rounds: list[list[dict]]):
        self.spec = step
        self.rounds = list(rounds)
        self.asked: list = []
        self.written: list = []

    def step(self, run_id, step):
        assert (run_id, step) == (self.spec.run_id, self.spec.step)
        return self.spec

    def round(self, run_id, request):
        self.asked.append(request)
        return self.rounds.pop(0)

    def events(self, run_id, payload):
        assert payload.step == self.spec.step
        self.written.extend((event.kind, event.data) for event in payload.events)


class FakeMcp:
    """An MCP session with one tool, `get_node`, that answers every call with `{"hostname": "core-1"}`."""

    TOOLS = [SimpleNamespace(name="get_node", description="A node.", inputSchema={"type": "object"})]

    def __init__(self):
        self.called: list = []

    async def call_tool(self, name, arguments):
        self.called.append((name, arguments))
        return SimpleNamespace(content=[SimpleNamespace(text='{"hostname": "core-1"}')])


@pytest.fixture
def mcp(monkeypatch):
    fake = FakeMcp()

    async def open_mcp(stack, step):
        return fake, FakeMcp.TOOLS

    monkeypatch.setattr(HandleAgentStep, "open_mcp", staticmethod(open_mcp))
    return fake


def run(runs: FakeAIRuns):
    client = SimpleNamespace(workers=SimpleNamespace(ai_runs=runs))
    job = SimpleNamespace(id=9, type="acex.ai.agent_step", data={"run_id": runs.spec.run_id, "step": runs.spec.step})
    return HandleAgentStep().handle_hook(client, job)


def kinds(runs: FakeAIRuns) -> list[str]:
    return [kind for kind, _ in runs.written]


class TestAStep:
    def test_be_the_handler_of_agent_steps(self):
        assert HANDLERS["acex.ai.agent_step"] is HandleAgentStep

    def test_call_the_tools_as_the_agent_and_write_what_happened_in_order(self, mcp):
        runs = FakeAIRuns(step(), [calls(("get_node", {"node_id": 7}))])

        response = run(runs)

        assert response.success
        assert mcp.called == [("get_node", {"node_id": 7})]
        assert kinds(runs) == ["assistant", "tool_call", "tool_call", "tool_result"]
        assert runs.written[0][1]["tool_calls"][0]["arguments"] == {"node_id": 7}
        assert [data["status"] for kind, data in runs.written if kind == "tool_call"] == ["running", "ok"]
        assert runs.written[-1][1] == {"call_id": "c0", "name": "get_node", "output": '{"hostname": "core-1"}'}
        assert response.result["loop_state"] == {
            "phase": "tools",
            "rounds": 1,
            "corrections": 0,
            "used_tools": True,
            "closing_attempts": 0,
            "answered": False,
        }

    def test_offer_the_mcp_tools_plan_and_report_and_take_one_round(self, mcp):
        runs = FakeAIRuns(step(), [calls(("get_node", {"node_id": 7}))])

        run(runs)

        [request] = runs.asked
        assert (request.step, request.tool_choice) == (1, "auto")
        assert [tool["name"] for tool in request.tools] == ["get_node", "plan", "report"]

    def test_go_on_from_where_the_loop_stood(self, mcp):
        runs = FakeAIRuns(step(loop_state={"phase": "closing", "rounds": 25, "used_tools": True}), [[]])
        runs.rounds = [[{"kind": "text", "text": "The core is fine."}]]

        response = run(runs)

        assert runs.asked[0].tool_choice == "none"
        assert response.result["loop_state"]["phase"] == "done"
        assert runs.written == [("assistant", {"text": "The core is fine.", "tool_calls": [], "state": None})]

    def test_keep_the_providers_state_with_the_answer(self, mcp):
        state = {"kind": "state", "data": [{"type": "reasoning", "id": "rs_1"}]}
        runs = FakeAIRuns(step(), [[*calls(("get_node", {"node_id": 7})), state]])

        run(runs)

        assert runs.written[0][1]["state"] == [{"type": "reasoning", "id": "rs_1"}]


class TestAReport:
    REPORT = {
        "summary": "Two core switches run an old IOS-XE.",
        "severity": "warning",
        "findings": [{"title": "Old IOS-XE", "severity": "warning", "nodes": [7, 8], "suggested_action": "Upgrade."}],
    }

    def test_be_written_to_the_transcript(self, mcp):
        runs = FakeAIRuns(step(), [calls(("report", self.REPORT))])

        assert run(runs).success

        assert kinds(runs) == ["assistant", "report", "tool_result"]
        report = runs.written[1][1]
        assert (report["severity"], report["findings"][0]["nodes"]) == ("warning", [7, 8])

    def test_be_refused_back_to_the_model_when_it_is_not_valid(self, mcp):
        runs = FakeAIRuns(step(), [calls(("report", {"summary": "All fine."}))])

        assert run(runs).success

        assert kinds(runs) == ["assistant", "tool_result"]
        assert "Not a valid report" in runs.written[-1][1]["output"]


class TestAPlan:
    def test_be_written_with_the_steps_that_have_a_description(self, mcp):
        plan = {"goal": "Check the core", "steps": [{"description": "Read core-1", "tool": "get_node"}, {"tool": 4}]}
        runs = FakeAIRuns(step(), [calls(("plan", plan))])

        run(runs)

        assert runs.written[1] == (
            "plan",
            {"goal": "Check the core", "steps": [{"description": "Read core-1", "tool": "get_node"}]},
        )


class TestAFailedStep:
    def test_fail_with_what_the_gateway_said_when_the_model_failed(self, mcp):
        runs = FakeAIRuns(step(), [[{"kind": "error", "message": "every model in the chain failed"}]])

        response = run(runs)

        assert not response.success
        assert response.error == "The model failed: every model in the chain failed"
        assert runs.written == []

    def test_fail_when_no_mcp_server_is_configured(self):
        response = run(FakeAIRuns(step(mcp_server_url=None), []))

        assert not response.success
        assert "No MCP server is configured" in response.error

    def test_fail_when_the_mcp_server_cannot_be_reached(self):
        response = run(FakeAIRuns(step(mcp_server_url="http://127.0.0.1:9/mcp"), []))

        assert not response.success
        assert response.error.startswith("The MCP server at http://127.0.0.1:9/mcp could not be reached")


class TestSkills:
    SKILLS = [{"name": "uplink-check", "description": "How to check uplinks.", "instructions": "1. List the nodes."}]

    def test_offer_load_skill_only_to_an_agent_with_skills(self, mcp):
        without, with_skills = FakeAIRuns(step(), [calls()]), FakeAIRuns(step(skills=self.SKILLS), [calls()])
        run(without)
        run(with_skills)
        assert "load_skill" not in [tool["name"] for tool in without.asked[0].tools]
        assert [tool["name"] for tool in with_skills.asked[0].tools] == ["get_node", "plan", "report", "load_skill"]

    def test_give_the_model_the_instructions_of_the_skill_it_loads(self, mcp):
        runs = FakeAIRuns(step(skills=self.SKILLS), [calls(("load_skill", {"name": "uplink-check"}))])

        run(runs)

        assert mcp.called == []
        assert [data["status"] for kind, data in runs.written if kind == "tool_call"] == ["ok"]
        assert '"instructions": "1. List the nodes."' in runs.written[-1][1]["output"]


class FakeTickets:
    """The backend's `/tickets`, as the agent reaches it with its own token: keeps what the agent finished."""

    finished: list = []
    refuse: str | None = None

    def __init__(self, rest):
        self.token = rest.auth.get_token()

    def finish(self, id, payload):
        if FakeTickets.refuse:
            raise RuntimeError(FakeTickets.refuse)
        FakeTickets.finished.append((self.token, id, payload))


class TestATurnOnATicket:
    FINISH = {"outcome": "waiting", "comment": "1. Which uplink?"}

    @pytest.fixture(autouse=True)
    def tickets(self, monkeypatch):
        monkeypatch.setattr("acex_worker.handlers.ai_agent_step.Tickets", FakeTickets)
        FakeTickets.finished, FakeTickets.refuse = [], None

    @staticmethod
    def run(runs: FakeAIRuns):
        client = SimpleNamespace(
            workers=SimpleNamespace(ai_runs=runs), api_url="http://api/api/v1", verify=True, timeout=30.0
        )
        job = SimpleNamespace(id=9, type="acex.ai.agent_step", data={"run_id": 3, "step": 1})
        return HandleAgentStep().handle_hook(client, job)

    def test_end_with_finish_ticket_in_place_of_report(self, mcp):
        runs = FakeAIRuns(step(ticket_id="42"), [calls(("finish_ticket", self.FINISH))])

        assert self.run(runs).success

        assert [tool["name"] for tool in runs.asked[0].tools] == ["get_node", "plan", "finish_ticket"]
        [(token, ticket_id, finish)] = FakeTickets.finished
        assert (token, ticket_id, finish.outcome, finish.comment) == (
            "agent-token",
            "42",
            "waiting",
            "1. Which uplink?",
        )
        assert kinds(runs) == ["assistant", "report", "tool_result"]
        assert runs.written[1][1]["summary"] == "1. Which uplink?"

    def test_give_what_the_api_refused_back_to_the_model(self, mcp):
        FakeTickets.refuse = "422: the comment is too long"
        runs = FakeAIRuns(step(ticket_id="42"), [calls(("finish_ticket", self.FINISH))])

        assert self.run(runs).success

        assert kinds(runs) == ["assistant", "tool_result"]
        assert "the comment is too long" in runs.written[-1][1]["output"]

    def test_refuse_a_hand_over_to_no_one(self, mcp):
        runs = FakeAIRuns(step(ticket_id="42"), [calls(("finish_ticket", {"outcome": "handed_over", "comment": "x"}))])

        assert self.run(runs).success

        assert FakeTickets.finished == [] and "An assignee is given" in runs.written[-1][1]["output"]
