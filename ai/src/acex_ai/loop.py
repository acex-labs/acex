"""The agentic tool loop: let the model call tools, read the results and call
more before answering, streaming every round as it is generated.

The loop runs a step at a time: one model round and the tool calls it made. Its
state between steps (`LoopState`) is plain data, so a run can be carried on by
another process: the backend's assistant runs every step of a request at once,
a worker runs one step of an agent's run per job."""

import dataclasses
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .events import UsageEvent
from .tools import Toolbox
from .types import (
    AssistantRound,
    ConversationItem,
    Message,
    RoundState,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolResult,
    Turn,
    Usage,
)

logger = logging.getLogger("acex_ai")

#: Sent when a model wrote its tool call into the text instead of making it.
TOOL_CALL_AS_TEXT = (
    "That tool call was written as text, so it did not run and produced no result. "
    "Call the tool through the function-calling interface instead."
)

#: Closes the tool-calling phase once the rounds run out. Without being told the
#: turn is over, a model reads the absence of tools as "write the call yourself".
FINAL_ANSWER_NUDGE = (
    "You now have the tool results. Answer the question in prose, based on what those results "
    "actually show. The tool-calling phase is over — do not call or write any further tool calls. "
    "If something you wanted to check is still unknown, say so plainly instead of trying again."
)

#: Used when a closing attempt produced no text at all.
FINAL_ANSWER_RETRY = (
    "You produced no answer. Write it now, in plain prose, using only the tool results already "
    "in this conversation. Do not write tool-call syntax of any kind."
)

#: Better an honest sentence than an empty reply that reads as a crash.
NO_ANSWER = (
    "I gathered the information but couldn't turn it into an answer. "
    "The tool results above are what I found — ask again and I'll try to summarise them."
)


class ToolSyntaxFilter:
    """Keeps tool-call syntax a model wrote as text out of the answer.

    Some models write their native call syntax into the content when the
    provider did not turn it into a structured call. Everything from the
    marker on is dropped. The marker can straddle two streamed pieces, so
    trailing text that could still become it is held until the next piece.
    """

    MARKER = "<tool_call"

    def __init__(self):
        self.buffer = ""
        self.suppressed = False

    def feed(self, text: str) -> str:
        """The part of the text that is safe to show now."""
        if self.suppressed:
            return ""
        self.buffer += text
        at = self.buffer.find(self.MARKER)
        if at >= 0:
            self.suppressed = True
            emit, self.buffer = self.buffer[:at], ""
            return emit
        emit, self.buffer = self.hold(self.buffer)
        return emit

    def flush(self) -> str:
        rest, self.buffer = ("" if self.suppressed else self.buffer), ""
        return rest

    @classmethod
    def hold(cls, buffer: str) -> tuple[str, str]:
        """Split a buffer into (safe to emit, hold back)."""
        for length in range(len(cls.MARKER) - 1, 0, -1):
            if buffer.endswith(cls.MARKER[:length]):
                return buffer[:-length], buffer[-length:]
        return buffer, ""


class ModelSession(Protocol):
    """The model a request talks to. The backend's is its router, with failover along a chain; a worker's is the
    backend's gateway."""

    #: What the request is for, in log lines: "chat", "analysis", an agent's run.
    task: str

    def stream(self, turn: Turn) -> AsyncIterator[StreamEvent]: ...

    def usage_details(self, usage: Usage) -> dict | None:
        """Who answered and what it cost: provider, model, cost, currency. None while no model has answered."""


@dataclass(slots=True)
class RoundResult:
    """What one round produced. `text` is what the user saw, `raw` all of it."""

    text: str = ""
    raw: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    state: Any = None
    suppressed: bool = False


@dataclass(slots=True)
class LoopState:
    """Where a request is between steps. Plain data, so another process can take the next step.

    `tools` while the model may still call tools, `closing` once it must answer, `done` when it has.
    """

    phase: Literal["tools", "closing", "done"] = "tools"
    #: Rounds taken while tools were offered, corrections included.
    rounds: int = 0
    corrections: int = 0
    used_tools: bool = False
    closing_attempts: int = 0
    #: Some text was shown already: a later round's text is set apart from it.
    answered: bool = False
    usage: Usage = field(default_factory=Usage)
    usage_reported: bool = False

    def dump(self) -> dict:
        """As JSON data, to keep between steps."""
        return dataclasses.asdict(self)

    @classmethod
    def load(cls, data: dict | None) -> "LoopState":
        """From what `dump` gave; a new state from None."""
        if not data:
            return cls()
        known = {key: value for key, value in data.items() if key in cls.__dataclass_fields__}
        return cls(**{**known, "usage": Usage(**(known.get("usage") or {}))})


class ToolLoop:
    """Runs one request: rounds until the model answers in text, at most
    max_rounds of them, then a closing round that has to answer.

    Yields the answer text as it streams, the toolbox's UI events, and one
    UsageEvent at the end when the provider reported usage. Mutates the
    conversation it is given.
    """

    #: Closing rounds that may come back empty before the loop gives up with NO_ANSWER.
    CLOSING_ATTEMPTS = 2

    def __init__(
        self,
        session: ModelSession,
        toolbox: Toolbox,
        max_rounds: int = 5,
        max_tokens: int | None = None,
    ):
        self.session = session
        self.toolbox = toolbox
        self.max_rounds = max_rounds
        self.max_tokens = max_tokens
        self.started_at = time.monotonic()
        self.first_output_at: float | None = None

    async def run(self, conversation: list[ConversationItem], state: LoopState | None = None):
        """Every step of the request, then its usage."""
        state = state or LoopState()
        while state.phase != "done":
            async for piece in self.step(conversation, state):
                yield piece
        if usage := self.usage_event(state):
            yield usage

    async def step(self, conversation: list[ConversationItem], state: LoopState):
        """One round, and the tool calls it made. Moves `state` on; the request is answered when its phase is
        `done`."""
        if state.phase == "tools":
            async for piece in self._tools_step(conversation, state):
                yield piece
        elif state.phase == "closing":
            async for piece in self._closing_step(conversation, state):
                yield piece

    async def _tools_step(self, conversation: list[ConversationItem], state: LoopState):
        state.rounds += 1
        result = RoundResult()
        async for piece in self._round(conversation, "auto", result, state):
            yield piece

        if not result.tool_calls:
            if result.suppressed and state.corrections < 1:
                state.corrections += 1
                logger.warning(f"[AI] model wrote a tool call as text for task '{self.session.task}'; asking again")
                conversation.append(AssistantRound(result.raw, []))
                conversation.append(Message("user", TOOL_CALL_AS_TEXT))
            elif result.text.strip():
                self._answered(conversation, state, result)
                return
            else:
                self._close(conversation, state)
                return
        else:
            state.used_tools = True
            conversation.append(AssistantRound(result.raw, result.tool_calls, result.state))
            for call in result.tool_calls:
                async for item in self.toolbox.run(call):
                    if isinstance(item, ToolResult):
                        conversation.append(item)
                    else:
                        yield item

        if state.rounds >= self.max_rounds:
            self._close(conversation, state)

    def _close(self, conversation: list[ConversationItem], state: LoopState) -> None:
        """From now on the model has to answer. It is told this is the closing turn; tools stay declared so it keeps
        their context, but tool_choice "none" makes it answer."""
        state.phase = "closing"
        if state.used_tools:
            conversation.append(Message("user", FINAL_ANSWER_NUDGE))

    async def _closing_step(self, conversation: list[ConversationItem], state: LoopState):
        result = RoundResult()
        async for piece in self._round(conversation, "none", result, state):
            yield piece
        if result.text.strip():
            self._answered(conversation, state, result)
            return
        state.closing_attempts += 1
        logger.warning(f"[AI] empty answer for task '{self.session.task}' (attempt {state.closing_attempts})")
        if result.raw:
            conversation.append(AssistantRound(result.raw, []))
        conversation.append(Message("user", FINAL_ANSWER_RETRY))
        if state.closing_attempts >= self.CLOSING_ATTEMPTS:
            state.phase = "done"
            conversation.append(AssistantRound(NO_ANSWER, []))
            yield NO_ANSWER

    @staticmethod
    def _answered(conversation: list[ConversationItem], state: LoopState, result: RoundResult) -> None:
        """The model answered: the answer ends the conversation, so that it holds the whole of the request."""
        conversation.append(AssistantRound(result.text, [], result.state))
        state.phase = "done"

    async def _round(
        self, conversation: list[ConversationItem], tool_choice: str, result: RoundResult, state: LoopState
    ):
        """Stream one round into `result`, yielding the text the user should see."""
        turn = Turn(
            model="",
            conversation=conversation,
            tools=self.toolbox.specs,
            tool_choice=tool_choice,
            max_tokens=self.max_tokens,
        )
        syntax = ToolSyntaxFilter()
        async for event in self.session.stream(turn):
            if self.first_output_at is None:
                self.first_output_at = time.monotonic()
            if isinstance(event, TextDelta):
                result.raw += event.text
                text = syntax.feed(event.text)
                if text:
                    yield self._text(text, result, state)
            elif isinstance(event, ToolCall):
                result.tool_calls.append(event)
            elif isinstance(event, RoundState):
                result.state = event.data
            else:
                state.usage.add(event)
                state.usage_reported = True
        text = syntax.flush()
        if text:
            yield self._text(text, result, state)
        result.suppressed = syntax.suppressed
        if result.suppressed:
            logger.warning(f"[AI] suppressed tool-call syntax from the answer for task '{self.session.task}'")

    @staticmethod
    def _text(text: str, result: RoundResult, state: LoopState) -> str:
        """Text for the user; a round's first text is set apart from an earlier round's."""
        if not result.text and state.answered:
            text = "\n\n" + text
        result.text += text
        state.answered = True
        return text

    def usage_event(self, state: LoopState) -> UsageEvent | None:
        """Usage summed over the request's rounds, with who answered, its cost and throughput.

        tokens_per_second covers generation (first output → end), which is the
        number users perceive as speed.
        """
        if not state.usage_reported:
            return None
        details = self.session.usage_details(state.usage)
        if details is None:
            return None
        usage = state.usage
        now = time.monotonic()
        generating = now - (self.first_output_at or self.started_at)
        return UsageEvent(
            {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "reasoning_tokens": usage.reasoning_tokens,
                "cached_tokens": usage.cached_tokens,
                "co2_grams": usage.co2_grams,
                **details,
                "elapsed_seconds": round(now - self.started_at, 2),
                "tokens_per_second": (
                    round(usage.completion_tokens / generating, 1)
                    if usage.completion_tokens and generating > 0
                    else None
                ),
            }
        )
