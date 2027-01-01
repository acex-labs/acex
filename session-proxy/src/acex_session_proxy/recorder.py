"""What a person typed, as lines: from keystrokes to lines (`LineAssembler`), and from lines to the API with a window
after which the session ends (`RecordSink`)."""

import asyncio
import codecs
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from acex_devkit.models.ssh_session import MAX_RECORDED_LINE, MAX_RECORDS_PER_CALL, SshSessionRecord

from acex_session_proxy.masking import mask

logger = logging.getLogger("acex_session_proxy")

#: What is stored for a line typed at a prompt that does not echo.
HIDDEN_INPUT = "<hidden input>"
#: What is stored for a line that was brought back from the history of the device and not typed.
FROM_HISTORY = "<recalled from history>"

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-Z\\-_]|\x1b\][^\x07]*\x07")
#: A prompt that asks for something secret, at the end of what the device last wrote.
_SECRET_PROMPT = re.compile(r"(?i)\b(pass(?:word|phrase|code)?|secret|pin|otp|token)\b[^\n]{0,40}[:?]\s*$")
#: Characters of what the device last wrote that are kept, to recognise a prompt.
_TAIL = 200


class LineAssembler:
    """Turns what a person types into the lines they finished. It follows the keys that edit a line (backspace, the
    cursor keys, Ctrl-A/E/K/U/W) and skips the other escape sequences. Tab completion and the history change a line in
    ways only the echo of the device shows, so a line is stored as it was typed, and a line that only came back from
    the history is stored as such. Input to a prompt for a secret is never kept: the line is stored as
    `<hidden input>`.

    The lines finished in this session are kept (as they are stored, so with the secrets replaced) to follow the keys
    that walk the history. A line taken from it, and maybe edited, is stored with `<recalled from history>` after it:
    it is put together from what was typed earlier, and the device may hold other lines. Past the oldest line it
    knows of, the line is not known, and only the marker is stored."""

    def __init__(self):
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._line: list[str] = []
        self._pos = 0
        self._tail = ""
        self._hidden = False
        self._started = False
        self._recalled = False
        #: The lines finished so far, and where the keys that walk the history are in them.
        self._history: list[str] = []
        self._at = 0
        #: The person went further back than the lines this knows of, so what the line holds is not known.
        self._unknown = False
        self._escape: str | None = None
        self._last_was_cr = False

    def note_output(self, data: bytes) -> None:
        """What the device wrote: the end of it is what a prompt looks like."""
        text = _ANSI.sub("", data.decode("utf-8", errors="replace")).replace("\r", "")
        text = self._tail + text
        self._tail = text.rsplit("\n", 1)[-1][-_TAIL:]

    def feed(self, data: bytes) -> list[str]:
        """The lines that the bytes finished, masked."""
        finished = []
        for char in self._decoder.decode(data):
            line = self._char(char)
            if line is not None:
                finished.append(line)
        return finished

    def _begin(self) -> None:
        if not self._started:
            self._started = True
            self._hidden = bool(_SECRET_PROMPT.search(self._tail))

    def _char(self, char: str) -> str | None:
        if self._escape is not None:
            self._in_escape(char)
            return None
        if char == "\x1b":
            self._escape = ""
            return None
        if char in "\r\n":
            skip = char == "\n" and self._last_was_cr
            self._last_was_cr = char == "\r"
            return None if skip else self._finish()
        self._last_was_cr = False
        if char in _EDITS:
            getattr(self, _EDITS[char])()
            return None
        if char < " " and char != "\t":
            return None
        if char == "\t":  # what the device completes it to is only in its echo
            self._begin()
            return None
        self._begin()
        self._line.insert(self._pos, char)
        self._pos += 1
        return None

    def _in_escape(self, char: str) -> None:
        self._escape += char
        sequence = self._escape
        if sequence[0] == "[":
            done = len(sequence) > 1 and "@" <= char <= "~"
        elif sequence[0] == "O":
            done = len(sequence) == 2
        else:
            done = True
        if len(sequence) > 32:
            done = True
        if not done:
            return
        self._escape = None
        action = _SEQUENCES.get(sequence)
        if action:
            getattr(self, action)()

    def _backspace(self) -> None:
        if self._pos:
            del self._line[self._pos - 1]
            self._pos -= 1

    def _delete(self) -> None:
        if self._pos < len(self._line):
            del self._line[self._pos]

    def _kill_to_start(self) -> None:
        del self._line[: self._pos]
        self._pos = 0

    def _kill_to_end(self) -> None:
        del self._line[self._pos :]

    def _kill_word(self) -> None:
        end = self._pos
        while self._pos and self._line[self._pos - 1] == " ":
            self._pos -= 1
        while self._pos and self._line[self._pos - 1] != " ":
            self._pos -= 1
        del self._line[self._pos : end]

    def _home(self) -> None:
        self._pos = 0

    def _end(self) -> None:
        self._pos = len(self._line)

    def _left(self) -> None:
        self._pos = max(0, self._pos - 1)

    def _right(self) -> None:
        self._pos = min(len(self._line), self._pos + 1)

    def _load(self, text: str) -> None:
        self._line = list(text)
        self._pos = len(self._line)

    def _older(self) -> None:
        self._begin()
        self._recalled = True
        if self._at > 0:
            self._at -= 1
            self._load(self._history[self._at])
        else:
            # The device may show lines from before this session, or that it did not keep: this cannot tell.
            self._unknown = True
            self._load("")

    def _newer(self) -> None:
        self._begin()
        self._recalled = True
        if self._at < len(self._history):
            self._at += 1
            self._load(self._history[self._at] if self._at < len(self._history) else "")

    def _abort(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self._line.clear()
        self._pos = 0
        self._started = False
        self._hidden = False
        self._recalled = False
        self._unknown = False
        self._at = len(self._history)

    def _remember(self, stored: str) -> None:
        if not self._history or self._history[-1] != stored:
            self._history.append(stored)

    def _finish(self) -> str | None:
        text = "".join(self._line).strip()
        hidden, recalled, unknown, started = self._hidden, self._recalled, self._unknown, self._started
        self._reset()
        if not started:
            return None
        if hidden:
            return HIDDEN_INPUT
        if recalled and unknown:
            return (f"{FROM_HISTORY} {mask(text)}" if text else FROM_HISTORY)[:MAX_RECORDED_LINE]
        if not text:
            return None
        stored = mask(text)[:MAX_RECORDED_LINE]
        self._remember(stored)
        self._at = len(self._history)
        if recalled:
            return f"{stored} {FROM_HISTORY}"[:MAX_RECORDED_LINE]
        return stored


#: The control characters that edit the line, and what they do.
_EDITS = {
    "\x7f": "_backspace",
    "\x08": "_backspace",
    "\x04": "_delete",
    "\x15": "_kill_to_start",
    "\x0b": "_kill_to_end",
    "\x17": "_kill_word",
    "\x01": "_home",
    "\x05": "_end",
    "\x02": "_left",
    "\x06": "_right",
    "\x10": "_older",
    "\x0e": "_newer",
    "\x03": "_abort",
}
#: The escape sequences that matter, as they follow the escape character.
_SEQUENCES = {
    "[A": "_older",
    "[B": "_newer",
    "OA": "_older",
    "OB": "_newer",
    "[C": "_right",
    "OC": "_right",
    "[D": "_left",
    "OD": "_left",
    "[H": "_home",
    "OH": "_home",
    "[1~": "_home",
    "[F": "_end",
    "OF": "_end",
    "[4~": "_end",
    "[3~": "_delete",
}


#: When a session is over and the last lines have not been taken, the time before the next try and the longest time
#: between two, in seconds.
FINISH_FIRST_WAIT = 0.5
FINISH_LONGEST_WAIT = 4.0


class RecordFailed(Exception):
    """The lines typed cannot be written down, and the session must end."""


class RecordSink:
    """Sends the typed lines to the API in order, in batches, and keeps those it has no acknowledgement for. The window
    is how old the oldest of them may be and how many bytes they may come to: beyond it the session ends, because what
    is typed is no longer written down."""

    def __init__(
        self,
        send: Callable[[list[SshSessionRecord]], Awaitable[int]],
        *,
        window_seconds: float,
        window_bytes: int,
        flush_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._send = send
        self._window_seconds = window_seconds
        self._window_bytes = window_bytes
        self._flush_seconds = flush_seconds
        self._clock = clock
        self._pending: list[tuple[SshSessionRecord, float]] = []
        self._seq = 0
        self._wake = asyncio.Event()
        self.failed: str | None = None
        self.lines = 0

    def add(self, line: str) -> None:
        self._seq += 1
        self.lines += 1
        self._pending.append((SshSessionRecord(seq=self._seq, at=datetime.now(UTC), line=line), self._clock()))
        self._check_window()
        self._wake.set()

    @property
    def unacknowledged_bytes(self) -> int:
        return sum(len(record.line.encode()) + 32 for record, _ in self._pending)

    def _check_window(self) -> None:
        if self.failed or not self._pending:
            return
        oldest = self._clock() - self._pending[0][1]
        if oldest > self._window_seconds:
            self.failed = f"the API has not taken the typed lines for {int(oldest)} s"
        elif self.unacknowledged_bytes > self._window_bytes:
            self.failed = "the API has not taken the typed lines, and they are more than the window holds"

    async def run(self, on_failure: Callable[[str], Awaitable[None]]) -> None:
        """Send until cancelled. Calls `on_failure` once, with why, when the window is passed."""
        try:
            while True:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), self._flush_seconds)
                self._wake.clear()
                await self.flush()
                self._check_window()
                if self.failed:
                    await on_failure(self.failed)
                    return
        except asyncio.CancelledError:
            raise

    async def flush(self) -> None:
        """Send what is pending. A failure is kept and tried again by the next call."""
        while self._pending:
            batch = [record for record, _ in self._pending[:MAX_RECORDS_PER_CALL]]
            try:
                stored_up_to = await self._send(batch)
            except Exception as exc:
                logger.warning(f"the typed lines could not be sent ({type(exc).__name__}); they are kept")
                return
            self._pending = [(r, t) for r, t in self._pending if r.seq > stored_up_to]
            if stored_up_to < batch[-1].seq:
                return

    @property
    def unacknowledged(self) -> int:
        """How many lines the API has not taken yet."""
        return len(self._pending)

    async def finish(self, timeout: float) -> bool:
        """Send the rest before the session is closed, and again, a little later each time, until all of it is taken or
        `timeout` is out: the person and the device are gone by now, and a call that fails at this moment is
        otherwise the end of the lines that were not taken before. Returns whether all of it was taken."""

        async def until_taken() -> None:
            wait = FINISH_FIRST_WAIT
            while True:
                await self.flush()
                if not self._pending:
                    return
                await asyncio.sleep(wait)
                wait = min(wait * 2, FINISH_LONGEST_WAIT)

        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(until_taken(), timeout)
        return not self._pending
