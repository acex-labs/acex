"""A whole session in local mode: a person's ssh, the proxy, a device and the API, all on this computer."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import asyncssh
import pytest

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
