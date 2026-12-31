"""The tool loop runs a step at a time, and its state between steps is plain data, so that another process can take
the next step: the backend runs every step of a request at once, a worker one step of an agent's run per job."""

import json

from acex_ai.events import PlanEvent, ToolCallEvent, UsageEvent
from acex_ai.loop import FINAL_ANSWER_NUDGE, NO_ANSWER, LoopState, ToolLoop
from acex_ai.tools import PlanTool, Toolbox
from acex_ai.types import AssistantRound, Message, TextDelta, ToolCall, ToolResult, Usage


class FakeSession:
    """Answers each round with the next of the scripted rounds, and keeps the turns it was given."""

    task = "test"

    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.turns = []

    async def stream(self, turn):
        self.turns.append(turn)
        for event in self.rounds.pop(0):
            yield event

    def usage_details(self, usage):
        return {"provider": "p", "model": "m", "cost": None, "currency": None}


def call(name, arguments, id="c1"):
    return ToolCall(id, name, arguments, json.dumps(arguments))


async def collect(stream):
    return [piece async for piece in stream]


class TestAStep:
    async def should_be_one_round_and_the_tools_it_called(self):
        session = FakeSession([call("plan", {"steps": [{"description": "look"}]})], [TextDelta("Done.")])
        conversation, state = [Message("user", "hi")], LoopState()
        loop = ToolLoop(session, Toolbox((PlanTool(),)))

        first = await collect(loop.step(conversation, state))
        assert isinstance(first[0], PlanEvent) and state.phase == "tools" and state.used_tools
        assert isinstance(conversation[-2], AssistantRound) and isinstance(conversation[-1], ToolResult)

        second = await collect(loop.step(conversation, state))
        assert second == ["Done."] and state.phase == "done"
        assert len(session.turns) == 2

    async def should_end_the_conversation_with_the_answer(self):
        conversation = [Message("user", "hi")]
        await collect(ToolLoop(FakeSession([TextDelta("Hello.")]), Toolbox()).run(conversation))
        assert conversation[-1] == AssistantRound("Hello.", [])

    async def should_close_once_the_rounds_run_out(self):
        session = FakeSession([call("plan", {"steps": []})], [TextDelta("Summary.")])
        conversation, state = [Message("user", "hi")], LoopState()
        loop = ToolLoop(session, Toolbox((PlanTool(),)), max_rounds=1)
        await collect(loop.step(conversation, state))
        assert state.phase == "closing" and conversation[-1] == Message("user", FINAL_ANSWER_NUDGE)
        await collect(loop.step(conversation, state))
        assert state.phase == "done" and session.turns[-1].tool_choice == "none"

    async def should_give_up_with_an_honest_sentence_after_empty_closing_rounds(self):
        loop = ToolLoop(FakeSession([], [], []), Toolbox())
        conversation = [Message("user", "hi")]
        pieces = await collect(loop.run(conversation))
        assert pieces == [NO_ANSWER] and conversation[-1] == AssistantRound(NO_ANSWER, [])


class TestTheState:
    async def should_be_plain_data_that_another_loop_carries_on_from(self):
        rounds = ([call("plan", {"steps": []})], [TextDelta("Done."), Usage(10, 5)])
        conversation, state = [Message("user", "hi")], LoopState()
        await collect(ToolLoop(FakeSession(rounds[0]), Toolbox((PlanTool(),))).step(conversation, state))

        # As a worker would: the state comes back from where it was stored, in a new loop.
        state = LoopState.load(json.loads(json.dumps(state.dump())))
        later = ToolLoop(FakeSession(rounds[1]), Toolbox((PlanTool(),)))
        assert await collect(later.step(conversation, state)) == ["Done."]
        assert state.phase == "done" and state.usage.total_tokens == 15

    async def should_be_the_same_whether_run_at_once_or_a_step_at_a_time(self):
        def script():
            return FakeSession([call("plan", {"steps": []})], [TextDelta("Answer.")])

        at_once = await collect(ToolLoop(script(), Toolbox((PlanTool(),))).run([Message("user", "hi")]))
        conversation, state, stepped = [Message("user", "hi")], LoopState(), []
        loop = ToolLoop(script(), Toolbox((PlanTool(),)))
        while state.phase != "done":
            stepped += await collect(loop.step(conversation, state))
        assert [p for p in at_once if not isinstance(p, UsageEvent)] == stepped


class TestTheToolbox:
    async def should_run_a_local_tool_in_process(self):
        items = await collect(Toolbox((PlanTool(),)).run(call("plan", {"goal": "g", "steps": [{"description": "a"}]})))
        assert items[0] == PlanEvent("g", [{"description": "a"}])
        assert json.loads(items[1].output)["status"] == "shown_to_user"

    async def should_say_when_there_is_no_mcp_server_for_a_tool(self):
        items = await collect(Toolbox().run(call("get_node", {})))
        assert items[0] == ToolCallEvent("get_node", "error", "MCP tool server unavailable")

    async def should_tell_the_model_when_its_arguments_are_not_an_object(self):
        event, result = await collect(Toolbox((PlanTool(),)).run(ToolCall("c1", "plan", None, "{bad")))
        assert event.status == "error"
        assert "were not a JSON object" in result.output and "You sent: {bad" in result.output
