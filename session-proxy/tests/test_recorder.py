import asyncio

import pytest
from acex_session_proxy import recorder as recorder_module
from acex_session_proxy.masking import HIDDEN
from acex_session_proxy.recorder import FROM_HISTORY, HIDDEN_INPUT, LineAssembler, RecordSink


def typed(text: str, assembler: LineAssembler | None = None) -> list[str]:
    return (assembler or LineAssembler()).feed(text.encode())


class TestLines:
    def should_give_a_line_when_enter_is_pressed(self):
        assert typed("show version\r") == ["show version"]

    def should_give_several_lines_from_one_chunk(self):
        assert typed("a\rb\rc\r") == ["a", "b", "c"]

    def should_not_give_a_line_that_is_not_finished(self):
        assembler = LineAssembler()
        assert typed("show ver", assembler) == []
        assert typed("sion\r", assembler) == ["show version"]

    def should_count_cr_lf_as_one_enter(self):
        assert typed("a\r\nb\r\n") == ["a", "b"]

    def should_give_nothing_for_an_empty_line(self):
        assert typed("\r\r") == []

    def should_keep_a_multibyte_character_that_is_split_between_chunks(self):
        assembler = LineAssembler()
        data = "beskrivning åäö\r".encode()
        lines = assembler.feed(data[:14]) + assembler.feed(data[14:])
        assert lines == ["beskrivning åäö"]

    def should_cut_a_line_that_is_too_long(self):
        [line] = typed("a" * 5000 + "\r")
        assert len(line) == 2000


class TestEditing:
    def should_follow_backspace(self):
        assert typed("shwo\x7f\x7f\x7fhow version\r") == ["show version"]

    def should_follow_backspace_as_ctrl_h(self):
        assert typed("ab\x08c\r") == ["ac"]

    def should_not_go_before_the_start_with_backspace(self):
        assert typed("\x7f\x7fab\r") == ["ab"]

    def should_follow_ctrl_u_that_clears_before_the_cursor(self):
        assert typed("wrong\x15right\r") == ["right"]

    def should_give_up_a_line_on_ctrl_c(self):
        assembler = LineAssembler()
        assert typed("reload\x03", assembler) == []
        assert typed("show clock\r", assembler) == ["show clock"]

    def should_follow_ctrl_w(self):
        assert typed("show running config\x17-config\r") == ["show running -config"]

    def should_follow_the_cursor_keys(self):
        assert typed("show vrsion\x1b[D\x1b[D\x1b[D\x1b[D\x1b[De\x1b[F\r") == ["show version"]

    def should_follow_home_and_end(self):
        assert typed("version\x01show \x05 brief\r") == ["show version brief"]

    def should_follow_delete(self):
        assert typed("shoow\x1b[D\x1b[D\x1b[3~\r") == ["show"]

    def should_follow_ctrl_k(self):
        assert typed("show version\x1b[D\x1b[D\x1b[D\x1b[D\x1b[D\x1b[D\x1b[D\x0b\r") == ["show"]

    def should_skip_an_escape_sequence_it_does_not_know(self):
        assert typed("a\x1b[1;5Cb\x1bOPc\r") == ["abc"]

    def should_skip_bracketed_paste_markers(self):
        assert typed("\x1b[200~show version\x1b[201~\r") == ["show version"]

    def should_not_take_tab_as_part_of_a_line(self):
        assert typed("sh\tow\r") == ["show"]


class TestHistory:
    def should_say_that_a_line_came_back_from_the_history(self):
        assert typed("\x1b[A\r") == [FROM_HISTORY]

    def should_say_that_a_line_came_back_from_the_history_with_ctrl_p(self):
        assert typed("\x10\r") == [FROM_HISTORY]

    def should_keep_what_was_typed_after_a_recall(self):
        assert typed("\x1b[A vlan 10\r") == [f"{FROM_HISTORY} vlan 10"]

    def should_not_count_an_enter_on_nothing_as_a_recall(self):
        assert typed("\r") == []


class TestTheHistoryOfTheSession:
    UP = "\x1b[A"
    DOWN = "\x1b[B"

    def should_put_a_recalled_line_together_from_what_was_typed_before(self):
        assembler = LineAssembler()
        typed("show versoin\r", assembler)
        assert typed(f"{self.UP}\r", assembler) == [f"show versoin {FROM_HISTORY}"]

    def should_follow_an_edit_of_a_recalled_line(self):
        assembler = LineAssembler()
        typed("show versoin\r", assembler)
        assert typed(f"{self.UP}\x7f\x7f\x7fion\r", assembler) == [f"show version {FROM_HISTORY}"]

    def should_walk_back_and_forth_in_the_lines(self):
        assembler = LineAssembler()
        typed("one\rtwo\rthree\r", assembler)
        assert typed(f"{self.UP}{self.UP}\r", assembler) == [f"two {FROM_HISTORY}"]
        # The line that was just run is the newest now: two, three, two.
        assert typed(f"{self.UP}{self.UP}{self.UP}{self.DOWN}\r", assembler) == [f"three {FROM_HISTORY}"]

    def should_go_back_to_an_empty_line_past_the_newest(self):
        assembler = LineAssembler()
        typed("one\r", assembler)
        assert typed(f"{self.UP}{self.DOWN}\r", assembler) == []
        assert typed(f"{self.UP}{self.DOWN}two\r", assembler) == [f"two {FROM_HISTORY}"]

    def should_not_know_a_line_past_the_oldest_it_has_seen(self):
        assembler = LineAssembler()
        typed("one\r", assembler)
        assert typed(f"{self.UP}{self.UP}\r", assembler) == [FROM_HISTORY]

    def should_not_know_a_line_when_nothing_was_typed_before(self):
        assert typed(f"{self.UP}\r") == [FROM_HISTORY]

    def should_keep_a_line_it_walked_through_out_of_the_record(self):
        assembler = LineAssembler()
        typed("one\rtwo\r", assembler)
        assert typed(f"{self.UP}{self.UP}{self.DOWN}{self.DOWN}\r", assembler) == []

    def should_keep_the_secret_out_of_what_it_brings_back(self):
        assembler = LineAssembler()
        assert typed("enable secret hunter2\r", assembler) == [f"enable secret {HIDDEN}"]
        [again] = typed(f"{self.UP}\r", assembler)
        assert again == f"enable secret {HIDDEN} {FROM_HISTORY}"
        assert "hunter2" not in again

    def should_not_keep_what_was_typed_at_a_password_prompt(self):
        assembler = LineAssembler()
        assembler.note_output(b"Password: ")
        assert typed("hunter2\r", assembler) == [HIDDEN_INPUT]
        assembler.note_output(b"\r\nrouter#")
        assert typed(f"{self.UP}\r", assembler) == [FROM_HISTORY]

    def should_not_keep_the_same_line_twice_in_a_row(self):
        assembler = LineAssembler()
        typed("one\rtwo\rtwo\r", assembler)
        assert typed(f"{self.UP}{self.UP}\r", assembler) == [f"one {FROM_HISTORY}"]

    def should_start_the_walk_again_after_a_line(self):
        assembler = LineAssembler()
        typed("one\rtwo\r", assembler)
        typed(f"{self.UP}{self.UP}\r", assembler)
        assert typed(f"{self.UP}\r", assembler) == [f"one {FROM_HISTORY}"]

    def should_take_the_keys_that_walk_the_history_in_other_forms(self):
        assembler = LineAssembler()
        typed("one\rtwo\r", assembler)
        assert typed("\x10\r", assembler) == [f"two {FROM_HISTORY}"]
        assert typed("\x1bOA\x1bOA\x1bOB\r", assembler) == [f"two {FROM_HISTORY}"]


class TestMasking:
    def should_replace_a_secret_on_the_line(self):
        assert typed("enable secret hunter2\r") == [f"enable secret {HIDDEN}"]


class TestHiddenInput:
    def should_not_keep_what_is_typed_at_a_password_prompt(self):
        assembler = LineAssembler()
        assembler.note_output(b"router>enable\r\nPassword: ")
        assert typed("hunter2\r", assembler) == [HIDDEN_INPUT]

    def should_not_keep_it_at_other_prompts_for_a_secret(self):
        for prompt in [b"Enter passphrase: ", b"Enable Secret:", b"Password for admin: ", b"Token: ", b"Passcode:"]:
            assembler = LineAssembler()
            assembler.note_output(prompt)
            assert typed("abc\r", assembler) == [HIDDEN_INPUT], prompt

    def should_keep_a_line_typed_at_an_ordinary_prompt(self):
        assembler = LineAssembler()
        assembler.note_output(b"router#")
        assert typed("show version\r", assembler) == ["show version"]

    def should_look_at_the_last_line_of_the_output_only(self):
        assembler = LineAssembler()
        assembler.note_output(b"Password: \r\nrouter#")
        assert typed("show version\r", assembler) == ["show version"]

    def should_see_a_prompt_that_comes_in_pieces(self):
        assembler = LineAssembler()
        assembler.note_output(b"Pass")
        assembler.note_output(b"word: ")
        assert typed("hunter2\r", assembler) == [HIDDEN_INPUT]

    def should_ignore_colour_codes_in_the_prompt(self):
        assembler = LineAssembler()
        assembler.note_output(b"\x1b[1mPassword:\x1b[0m ")
        assert typed("hunter2\r", assembler) == [HIDDEN_INPUT]

    def should_go_back_to_normal_at_the_next_line(self):
        assembler = LineAssembler()
        assembler.note_output(b"Password: ")
        assert typed("hunter2\r", assembler) == [HIDDEN_INPUT]
        assembler.note_output(b"\r\nrouter#")
        assert typed("show clock\r", assembler) == ["show clock"]

    def should_give_nothing_for_a_secret_that_is_given_up(self):
        assembler = LineAssembler()
        assembler.note_output(b"Password: ")
        assert typed("hunt\x03", assembler) == []
        assembler.note_output(b"\r\nrouter#")
        assert typed("show clock\r", assembler) == ["show clock"]


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def sink(send, clock=None, **overrides) -> RecordSink:
    values = {"window_seconds": 30, "window_bytes": 65536, "flush_seconds": 0.05}
    values.update(overrides)
    return RecordSink(send, clock=clock or FakeClock(), **values)


class TestTheSink:
    async def should_send_the_lines_in_order_with_numbers_from_one(self):
        sent = []

        async def send(records):
            sent.extend(records)
            return records[-1].seq

        recorder = sink(send)
        for line in ["a", "b", "c"]:
            recorder.add(line)
        await recorder.flush()
        assert [(r.seq, r.line) for r in sent] == [(1, "a"), (2, "b"), (3, "c")]

    async def should_send_at_most_200_lines_in_a_call(self):
        sizes = []

        async def send(records):
            sizes.append(len(records))
            return records[-1].seq

        recorder = sink(send)
        for number in range(450):
            recorder.add(f"line {number}")
        await recorder.flush()
        assert sizes == [200, 200, 50]

    async def should_send_again_what_the_api_did_not_take(self):
        calls = []

        async def send(records):
            calls.append([r.seq for r in records])
            return 1 if len(calls) == 1 else records[-1].seq

        recorder = sink(send)
        for line in ["a", "b", "c"]:
            recorder.add(line)
        await recorder.flush()
        await recorder.flush()
        assert calls == [[1, 2, 3], [2, 3]]

    async def should_keep_the_lines_when_a_call_fails_and_send_them_later(self):
        state = {"down": True, "sent": []}

        async def send(records):
            if state["down"]:
                raise RuntimeError("down")
            state["sent"].extend(r.seq for r in records)
            return records[-1].seq

        recorder = sink(send)
        recorder.add("a")
        await recorder.flush()
        assert state["sent"] == []
        state["down"] = False
        recorder.add("b")
        await recorder.flush()
        assert state["sent"] == [1, 2]

    async def should_fail_when_the_oldest_line_has_waited_too_long(self):
        clock = FakeClock()

        async def send(records):
            raise RuntimeError("down")

        recorder = sink(send, clock=clock, window_seconds=30)
        recorder.add("a")
        assert recorder.failed is None
        clock.now = 31
        recorder.add("b")
        assert recorder.failed is not None

    async def should_not_fail_while_the_api_takes_the_lines(self):
        clock = FakeClock()

        async def send(records):
            return records[-1].seq

        recorder = sink(send, clock=clock, window_seconds=30)
        for number in range(10):
            clock.now = number * 20
            recorder.add("a")
            await recorder.flush()
        assert recorder.failed is None

    async def should_fail_when_the_lines_waiting_are_too_many_bytes(self):
        async def send(records):
            raise RuntimeError("down")

        recorder = sink(send, window_bytes=1000)
        for _ in range(5):
            recorder.add("x" * 100)
        assert recorder.failed is None
        for _ in range(10):
            recorder.add("x" * 100)
        assert recorder.failed is not None

    async def should_tell_when_it_fails_while_running(self):
        clock = FakeClock()
        told = asyncio.Event()
        why = []

        async def send(records):
            raise RuntimeError("down")

        async def on_failure(reason):
            why.append(reason)
            told.set()

        recorder = sink(send, clock=clock, window_seconds=30)
        task = asyncio.create_task(recorder.run(on_failure))
        recorder.add("a")
        clock.now = 40
        recorder.add("b")
        await asyncio.wait_for(told.wait(), 2)
        await task
        assert why and recorder.failed

    async def should_send_while_running(self):
        sent = []

        async def send(records):
            sent.extend(r.line for r in records)
            return records[-1].seq

        async def on_failure(reason):
            raise AssertionError(reason)

        recorder = sink(send)
        task = asyncio.create_task(recorder.run(on_failure))
        recorder.add("a")
        await asyncio.sleep(0.3)
        recorder.add("b")
        await asyncio.sleep(0.3)
        task.cancel()
        assert sent == ["a", "b"]

    async def should_say_whether_the_rest_was_taken_when_it_finishes(self):
        down = True

        async def send(records):
            if down:
                raise RuntimeError("down")
            return records[-1].seq

        recorder = sink(send)
        recorder.add("a")
        assert await recorder.finish(0.5) is False
        down = False
        assert await recorder.finish(0.5) is True

    async def should_try_again_until_the_api_takes_the_rest(self, monkeypatch):
        monkeypatch.setattr(recorder_module, "FINISH_FIRST_WAIT", 0.01)
        calls = 0
        taken: list[str] = []

        async def send(records):
            nonlocal calls
            calls += 1
            if calls < 4:
                raise RuntimeError("down")
            taken.extend(record.line for record in records)
            return records[-1].seq

        recorder = sink(send)
        recorder.add("a")
        recorder.add("b")
        assert await recorder.finish(5) is True
        assert (calls, taken) == (4, ["a", "b"])
        assert recorder.unacknowledged == 0

    async def should_give_up_when_the_time_is_out_and_say_how_many_lines_were_not_taken(self, monkeypatch):
        monkeypatch.setattr(recorder_module, "FINISH_FIRST_WAIT", 0.01)

        async def send(records):
            raise RuntimeError("down")

        recorder = sink(send)
        recorder.add("a")
        recorder.add("b")
        assert await recorder.finish(0.3) is False
        assert recorder.unacknowledged == 2

    @pytest.mark.parametrize("count", [0, 1])
    async def should_be_done_at_once_with_nothing_to_send(self, count):
        async def send(records):
            return records[-1].seq

        recorder = sink(send)
        for _ in range(count):
            recorder.add("a")
        assert await recorder.finish(0.5) is True
