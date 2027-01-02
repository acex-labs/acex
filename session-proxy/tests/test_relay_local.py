"""A whole session in local mode: a person's ssh, the proxy, a device and the API, all on this computer."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import asyncssh
import pytest
from acex_session_proxy import recorder as recorder_module
from acex_session_proxy import session as session_module

from tests.conftest import local_settings
from tests.fakes import until


async def person(proxy, session_id: str = "sess-1"):
    """What `ssh <session id>@proxy` does: no login, the session id as the user name."""
    return await asyncssh.connect(
        "127.0.0.1",
        proxy.port,
        username=session_id,
        known_hosts=None,
        client_keys=None,
        password=None,
        agent_path=None,
        encoding=None,
    )


async def type_into(process, text: str) -> None:
    process.stdin.write(text.encode())
    await asyncio.sleep(0.15)


async def read_until(process, marker: bytes, timeout: float = 5.0) -> bytes:
    seen = b""
    async with asyncio.timeout(timeout):
        while marker not in seen:
            seen += await process.stdout.read(4096)
    return seen


class TestAShellSession:
    async def should_log_in_with_the_stored_login_and_relay_the_device(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", term_size=(100, 30), encoding=None)
            seen = await read_until(process, b"router#")
            assert b"Welcome to router" in seen
            await type_into(process, "show version\r")
            assert b"% show version" in await read_until(process, b"router#")
            await type_into(process, "exit\r")
            await process.wait_closed()
        assert device.logins == [("admin", "s3cret-login")]
        assert device.lines == ["show version", "exit"]

    async def should_write_down_what_was_typed(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "show version\r")
            await type_into(process, "configure terminal\r")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.lines == ["show version", "configure terminal", "exit"]
        assert [record.seq for record in api.records] == [1, 2, 3]

    async def should_say_why_it_ended_when_the_person_leaves(self, proxy, api, device):
        server = await proxy()
        connection = await person(server)
        process = await connection.create_process(term_type="xterm", encoding=None)
        await read_until(process, b"router#")
        connection.close()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "person_left")]

    async def should_say_device_closed_when_the_device_ends_it(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "device_closed")]

    async def should_never_store_what_is_typed_at_a_password_prompt(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "enable\r")
            await read_until(process, b"Password:")
            await type_into(process, "hunter2-the-enable-password\r")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert device.secrets == ["hunter2-the-enable-password"]
        assert api.lines == ["enable", "<hidden input>", "exit"]
        assert "hunter2" not in " ".join(api.lines)

    async def should_mask_a_secret_on_a_command_line(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "enable secret 9 $9$abcdef\r")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.lines[0] == "enable secret 9 <REDACTED>"

    async def should_pass_the_size_of_the_terminal_on(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", term_size=(132, 43), encoding=None)
            await read_until(process, b"router#")
            assert device.terminal_sizes[0] == (132, 43)
            process.change_terminal_size(100, 40)
            await until(lambda: (100, 40) in device.terminal_sizes)
            await type_into(process, "exit\r")
            await process.wait_closed()


class TestWhatIsSentBeforeTheDeviceIsThere:
    """A person who types fast, pastes, or pipes a script into `ssh` sends their lines right behind the request for a
    shell, before the proxy has logged in to the device."""

    async def should_give_the_device_what_was_typed_before_its_prompt_and_write_it_down(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            process.stdin.write(b"show version\r")
            await until(lambda: device.lines == ["show version"])
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert device.lines == ["show version", "exit"]
        assert api.lines == ["show version", "exit"]

    async def should_run_a_piped_script_and_end_when_the_device_does(self, proxy, api, device):
        """`printf 'show version\\nexit\\n' | ssh <session>@proxy`: two lines and the end of input, at once."""
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(encoding=None)
            process.stdin.write(b"show version\nexit\n")
            process.stdin.write_eof()
            await asyncio.wait_for(process.wait_closed(), 10)
        await until(lambda: api.closed)
        assert device.lines == ["show version", "exit"]
        assert api.lines == ["show version", "exit"]
        assert api.closed[0][1] != "idle"

    async def should_pass_the_end_of_the_input_on_to_a_command(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            result = await asyncio.wait_for(connection.run("show clock", input=b"", check=False), 10)
        assert result.exit_status == 0
        assert device.commands == ["show clock"]

    async def should_end_a_session_that_is_sent_more_than_it_can_hold(self, proxy, api, device, monkeypatch):
        monkeypatch.setattr(session_module, "MAX_EARLY_BYTES", 16)
        relay = session_module.Relay(
            session_module.Services(
                settings=local_settings(), api=api, host_key=asyncssh.generate_private_key("ssh-ed25519")
            )
        )
        relay.from_person(b"show version\r", None)
        assert relay.reason is None
        relay.from_person(b"show clock\r", None)
        assert relay.reason == "input_too_early"
        assert relay.device_chan is None

    async def should_hold_the_end_of_the_input_until_the_device_is_there(self, proxy, api, device):
        relay = session_module.Relay(
            session_module.Services(
                settings=local_settings(), api=api, host_key=asyncssh.generate_private_key("ssh-ed25519")
            )
        )
        relay.person_eof()
        assert relay.reason is None
        assert relay._early_eof is True


class TestACommand:
    async def should_run_it_on_the_device_and_return_its_status(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            result = await connection.run("show clock", check=False)
        assert b"ran show clock" in result.stdout
        assert result.exit_status == 0
        assert device.commands == ["show clock"]
        await until(lambda: api.closed)
        assert api.lines == ["show clock"]

    async def should_pass_a_failing_status_on(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            result = await connection.run("fail", check=False)
        assert result.exit_status == 3

    async def should_mask_a_secret_in_a_command(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            await connection.run("snmp-server community topsecret RO", check=False)
        await until(lambda: api.closed)
        assert api.lines == ["snmp-server community <REDACTED> RO"]


class TestARefusedSession:
    async def should_tell_the_person_and_not_touch_the_device(self, proxy, api, device):
        server = await proxy()
        async with await person(server, "no-such-session") as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            stderr = await process.stderr.read()
            await process.wait_closed()
        assert b"There is no such session." in stderr
        assert device.logins == []
        assert api.closed == []

    async def should_refuse_a_session_that_is_used(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as first:
            process = await first.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            async with await person(server) as second:
                other = await second.create_process(term_type="xterm", encoding=None)
                assert b"already been used" in await other.stderr.read()
            await type_into(process, "exit\r")
            await process.wait_closed()
        assert len(device.logins) == 1

    async def should_tell_the_person_when_acex_cannot_be_reached(self, proxy, api, device):
        api.unavailable = True
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            assert b"could not reach ACEX" in await process.stderr.read()
        assert device.logins == []

    async def should_tell_the_person_when_the_device_refuses_the_login(self, proxy, api, device):
        api.password = "stale"
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            assert b"did not accept the stored login" in await process.stderr.read()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "device_login_refused")]

    async def should_not_say_what_the_login_is(self, proxy, api, device):
        api.password = "stale"
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            stderr = await process.stderr.read()
        assert b"s3cret-login" not in stderr
        assert b"admin" not in stderr

    async def should_allow_one_session_channel_on_a_connection(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            with pytest.raises(asyncssh.ChannelOpenError):
                await connection.create_process(term_type="xterm", encoding=None)
            await type_into(process, "exit\r")
            await process.wait_closed()

    async def should_refuse_a_port_forward(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            with pytest.raises(asyncssh.ChannelOpenError):
                await connection.open_connection("127.0.0.1", device.port)
            await type_into(process, "exit\r")
            await process.wait_closed()


class TestTheStatusOfASessionThatEndedHere:
    """`ssh host 'copy running-config startup-config' && next-step` goes on when ssh says success, so a session that
    was ended here, and in which the command may never have run, is not a success."""

    async def should_not_be_success_when_acex_refuses_the_session(self, proxy, api, device):
        api.refuse_with = "This session has already been used."
        server = await proxy()
        async with await person(server) as connection:
            result = await connection.run("copy running-config startup-config", check=False)
        assert device.commands == []
        assert result.exit_status == 255

    async def should_not_be_success_when_the_device_refuses_the_login(self, proxy, api, device):
        api.password = "stale"
        server = await proxy()
        async with await person(server) as connection:
            result = await connection.run("copy running-config startup-config", check=False)
        assert device.commands == []
        assert result.exit_status == 255

    async def should_not_be_success_when_acex_cannot_be_reached(self, proxy, api, device):
        api.unavailable = True
        server = await proxy()
        async with await person(server) as connection:
            result = await connection.run("copy running-config startup-config", check=False)
        assert device.commands == []
        assert result.exit_status == 255

    async def should_not_be_success_when_the_certificate_runs_out(self, proxy, api, device):
        api.expires_at = datetime.now(UTC) + timedelta(seconds=1)
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await process.wait_closed()
            assert process.exit_status == 255

    async def should_not_be_success_when_a_quiet_session_is_cut(self, proxy, api, device):
        server = await proxy(idle_seconds=0.3)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await process.wait_closed()
            assert process.exit_status == 255

    async def should_be_success_when_the_device_ends_the_session_by_itself(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "exit\r")
            await process.wait_closed()
            assert process.exit_status == 0

    async def should_give_the_status_of_the_device_when_it_gives_one(self, proxy, api, device):
        server = await proxy()
        async with await person(server) as connection:
            result = await connection.run("fail", check=False)
        assert result.exit_status == 3


class TestTheEndOfASession:
    async def should_end_when_the_certificate_runs_out(self, proxy, api, device):
        api.expires_at = datetime.now(UTC) + timedelta(seconds=1)
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await process.wait_closed()
            assert b"certificate of the session ran out" in await process.stderr.read()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "certificate_ended")]

    async def should_end_after_a_quiet_time(self, proxy, api, device):
        server = await proxy(idle_seconds=0.3)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "idle")]

    async def should_end_when_the_lines_cannot_be_written(self, proxy, api, device):
        api.record_fails = True
        server = await proxy(record_window_seconds=0.5, record_flush_seconds=0.1)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "show version\r")
            await process.wait_closed()
            assert b"can no longer be written down" in await process.stderr.read()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "record_failed")]

    async def should_end_when_the_unacknowledged_lines_are_too_many(self, proxy, api, device):
        api.record_fails = True
        server = await proxy(record_window_bytes=200, record_window_seconds=60, record_flush_seconds=0.1)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            with contextlib.suppress(BrokenPipeError):
                for _ in range(10):
                    await type_into(process, "show running-config interface\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "record_failed")]

    async def should_write_down_the_last_lines_when_acex_is_back_a_moment_after_the_end(
        self, proxy, api, device, monkeypatch
    ):
        """A call to ACEX that fails just as the device closes the session is not the end of the lines behind it."""
        monkeypatch.setattr(recorder_module, "FINISH_FIRST_WAIT", 0.05)
        api.record_fails = True
        server = await proxy(record_flush_seconds=30)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "reload\r")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await asyncio.sleep(0.3)
        assert api.closed == []
        api.record_fails = False
        await until(lambda: api.closed)
        assert api.lines == ["reload", "exit"]
        assert api.closed[0][1] == "device_closed"

    async def should_say_so_when_the_last_lines_were_never_taken(self, proxy, api, device, monkeypatch):
        monkeypatch.setattr(recorder_module, "FINISH_FIRST_WAIT", 0.05)
        monkeypatch.setattr(session_module, "FLUSH_AT_END", 0.5)
        api.record_fails = True
        server = await proxy(record_flush_seconds=30)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "reload\r")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.lines == []
        assert api.closed == [("sess-1", "record_incomplete")]

    async def should_not_send_the_line_that_it_could_not_write_down(self, proxy, api, device):
        api.record_fails = True
        server = await proxy(record_window_bytes=1, record_window_seconds=60)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "reload\r")
            await process.wait_closed()
        assert "reload" not in device.lines

    async def should_end_its_sessions_when_it_stops(self, proxy, api, device):
        server = await proxy()
        connection = await person(server)
        process = await connection.create_process(term_type="xterm", encoding=None)
        await read_until(process, b"router#")
        await server.stop()
        assert api.closed == [("sess-1", "proxy_stopping")]
        connection.close()

    async def should_write_down_the_last_lines_before_it_says_it_is_over(self, proxy, api, device):
        server = await proxy(record_flush_seconds=30)
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "show version\r")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.lines == ["show version", "exit"]


class TestALinkThatEndsAtTheEndOfTheCertificate:
    """The broker cuts the session when the certificate ends, a moment before the timer of the proxy runs out."""

    async def should_write_down_the_certificate_when_the_device_ends_it_just_before_the_end(self, proxy, api, device):
        api.expires_at = datetime.now(UTC) + timedelta(seconds=3)
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "certificate_ended")]

    async def should_write_down_the_certificate_when_the_person_is_cut_just_before_the_end(self, proxy, api, device):
        api.expires_at = datetime.now(UTC) + timedelta(seconds=3)
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "certificate_ended")]

    async def should_still_say_device_closed_when_the_device_ends_it_well_before_the_end(self, proxy, api, device):
        api.expires_at = datetime.now(UTC) + timedelta(seconds=30)
        server = await proxy()
        async with await person(server) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            await type_into(process, "exit\r")
            await process.wait_closed()
            assert process.exit_status == 0
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "device_closed")]


class TestTheLimits:
    async def should_turn_away_a_connection_beyond_the_limit(self, proxy, api, device):
        server = await proxy(max_sessions=1)
        first = await person(server)
        process = await first.create_process(term_type="xterm", encoding=None)
        await read_until(process, b"router#")
        with pytest.raises((asyncssh.Error, OSError)):
            await person(server, "sess-2")
        first.close()

    async def should_only_take_a_session_name_of_the_allowed_characters(self, proxy, api, device):
        server = await proxy()
        with pytest.raises(asyncssh.PermissionDenied):
            await asyncssh.connect(
                "127.0.0.1", server.port, username="a b;c", known_hosts=None, client_keys=None, agent_path=None
            )
