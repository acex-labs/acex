"""A session as the broker carries it: mutual TLS in both directions, the header line, and the device reached through
the broker's listener."""

import asyncio
import contextlib
import logging
import ssl
from datetime import UTC, datetime, timedelta

import asyncssh
import pytest
from acex_session_proxy import header, tls
from acex_session_proxy.link import Link
from acex_session_proxy.server import ProxyServer
from acex_session_proxy.session import Services
from acex_session_proxy.settings import ProxySettings

from tests.fakes import FakeDevice, until
from tests.pki import Authority

FRONT_NAME = "session-proxy.test"
BROKER_FRONT_NAME = "broker.test"
BACK_NAME = "broker-internal.test"
PROXY_CLIENT_NAME = "session-proxy-client.test"


class Broker:
    """The broker as the proxy sees it: it dials the proxy with the person's connection (front) and answers when the
    proxy dials it for the device (back)."""

    def __init__(self, authority: Authority, device: FakeDevice):
        self.authority = authority
        self.device = device
        self.answer = "OK"
        self.headers: list[bytes] = []
        self.peer_names: list[set[str]] = []
        self.backs: list[asyncio.StreamWriter] = []
        self.coalesce = False
        self.port = 0
        self.certificate = authority.issue("broker-internal", [BACK_NAME], server=True)
        self.front_certificate = authority.issue("broker-front", [BROKER_FRONT_NAME], client=True)
        self._server: asyncio.Server | None = None

    async def start(self) -> "Broker":
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(*self.certificate)
        context.load_verify_locations(cafile=self.authority.ca_file)
        context.verify_mode = ssl.CERT_REQUIRED
        self._server = await asyncio.start_server(self._back, "127.0.0.1", 0, ssl=context)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _back(self, reader, writer) -> None:
        self.peer_names.append(tls.dns_names(writer.get_extra_info("peercert")))
        line = await reader.readline()
        self.headers.append(line)
        self.backs.append(writer)
        if self.answer != "OK":
            writer.write(f"{self.answer}\n".encode())
            await writer.drain()
            writer.close()
            return
        device_reader, device_writer = await asyncio.open_connection("127.0.0.1", self.device.port)
        if self.coalesce:
            # The device's banner goes out in the same write as the answer.
            banner = await device_reader.readline()
            writer.write(b"OK\n" + banner)
        else:
            writer.write(b"OK\n")
        await writer.drain()

        async def copy(source, target):
            try:
                while data := await source.read(65536):
                    target.write(data)
                    await target.drain()
            except (OSError, ConnectionError):
                pass
            finally:
                with contextlib.suppress(Exception):
                    target.close()

        await asyncio.gather(copy(reader, device_writer), copy(device_reader, writer))

    async def open_front(self, port: int, session_id: str, *, certificate=None, server_name: str = FRONT_NAME):
        """Dial the proxy the way the broker does, and say which session this is."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_verify_locations(cafile=self.authority.ca_file)
        context.load_cert_chain(*(certificate or self.front_certificate))
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=context, server_hostname=server_name)
        writer.write(header.encode(session_id))
        await writer.drain()
        return reader, writer


async def ssh_over(reader, writer, username: str = "whoever"):
    """The person's ssh, over the stream of the front."""
    link = Link(reader, writer)
    sock = await link.start()
    connection = await asyncssh.connect(
        sock=sock, username=username, known_hosts=None, client_keys=None, password=None, agent_path=None, encoding=None
    )
    connection.link = link  # what carries the bytes has to live as long as the connection
    return connection


async def read_until(process, marker: bytes, timeout: float = 5.0) -> bytes:
    seen = b""
    async with asyncio.timeout(timeout):
        while marker not in seen:
            seen += await process.stdout.read(4096)
    return seen


@pytest.fixture
def authority(tmp_path):
    return Authority(tmp_path)


@pytest.fixture
async def broker(authority, device):
    fake = await Broker(authority, device).start()
    yield fake
    await fake.stop()


@pytest.fixture
async def proxy(authority, broker, api):
    started: list[ProxyServer] = []

    async def start(**overrides) -> ProxyServer:
        front = authority.issue("proxy-front", [FRONT_NAME], server=True)
        back = authority.issue("proxy-back", [PROXY_CLIENT_NAME], client=True)
        values = {
            "mode": "broker",
            "front_host": "127.0.0.1",
            "front_cert_file": front[0],
            "front_key_file": front[1],
            "front_ca_file": authority.ca_file,
            "front_allowed_names": [BROKER_FRONT_NAME],
            "broker_host": "127.0.0.1",
            "broker_port": broker.port,
            "broker_server_name": BACK_NAME,
            "back_cert_file": back[0],
            "back_key_file": back[1],
            "back_ca_file": authority.ca_file,
            "device_timeout_seconds": 10,
            "header_timeout_seconds": 2,
        }
        values.update(overrides)
        settings = ProxySettings(**values)
        services = Services(
            settings=settings,
            api=api,
            host_key=asyncssh.generate_private_key("ssh-ed25519"),
            back_contexts=tls.client_contexts(settings),
            tick=0.05,
        )
        server = ProxyServer(services, tls.server_contexts(settings))
        await server.start(port=0)
        started.append(server)
        return server

    yield start
    for server in started:
        await server.stop()


class TestASessionThroughTheBroker:
    async def should_reach_the_device_through_the_brokers_listener(self, proxy, broker, api, device):
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            process.stdin.write(b"show version\r")
            await read_until(process, b"% show version")
            process.stdin.write(b"exit\r")
            await process.wait_closed()
        await until(lambda: api.closed)
        assert device.logins == [("admin", "s3cret-login")]
        assert api.lines == ["show version", "exit"]
        assert api.closed == [("sess-1", "device_closed")]

    async def should_say_which_session_it_is_to_the_broker(self, proxy, broker, api, device):
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            process.stdin.write(b"exit\r")
            await process.wait_closed()
        assert broker.headers == [b"SESSION-RELAY/1 sess-1\n"]
        assert broker.peer_names == [{PROXY_CLIENT_NAME}]

    async def should_keep_the_devices_first_bytes_when_they_come_with_the_answer(self, proxy, broker, api, device):
        broker.coalesce = True
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            process.stdin.write(b"exit\r")
            await process.wait_closed()
        assert device.logins == [("admin", "s3cret-login")]

    async def should_open_the_way_to_the_device_only_after_the_person_arrived(self, proxy, broker, api, device):
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        await asyncio.sleep(0.3)
        assert broker.headers == []
        assert api.attach_calls == []
        writer.close()

    async def should_tell_the_person_why_the_broker_did_not_open_the_way(self, proxy, broker, api, device):
        broker.answer = "ERR session not attached"
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            assert b"has not received the person's connection" in await process.stderr.read()
        assert device.logins == []
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "broker_error")]

    async def should_tell_the_person_when_the_broker_cannot_be_reached(self, proxy, broker, api, device):
        server = await proxy(broker_port=1)
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            assert b"could not open the way to the device" in await process.stderr.read()
        assert device.logins == []

    async def should_not_trust_a_broker_listener_with_another_name(self, proxy, broker, api, device):
        server = await proxy(broker_server_name="someone-else.test")
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await process.stderr.read()
        assert device.logins == []
        assert broker.headers == []


class TestTheEndOfACertificateThroughTheBroker:
    async def should_write_down_the_certificate_when_the_broker_cuts_the_way_just_before_its_end(
        self, proxy, broker, api, device
    ):
        api.expires_at = datetime.now(UTC) + timedelta(seconds=3)
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            broker.backs[0].close()
            await process.wait_closed()
            assert process.exit_status == 255
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "certificate_ended")]

    async def should_say_device_closed_when_the_broker_cuts_the_way_well_before_the_end(
        self, proxy, broker, api, device
    ):
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer) as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            broker.backs[0].close()
            await process.wait_closed()
        await until(lambda: api.closed)
        assert api.closed == [("sess-1", "device_closed")]


class TestTheFront:
    async def should_turn_away_a_client_without_a_certificate(self, proxy, broker, api, device, authority):
        server = await proxy()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=authority.ca_file)
        with pytest.raises((ssl.SSLError, OSError, ConnectionError)):
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", server.port, ssl=context, server_hostname=FRONT_NAME
            )
            writer.write(header.encode("sess-1"))
            await writer.drain()
            assert await reader.read(1) == b""
            raise ConnectionError("closed")
        assert api.attach_calls == []

    async def should_turn_away_a_certificate_from_another_authority(self, proxy, broker, api, device, tmp_path):
        server = await proxy()
        other = Authority(tmp_path / "other" if (tmp_path / "other").mkdir() is None else tmp_path, "other-ca")
        certificate = other.issue("intruder", [BROKER_FRONT_NAME], client=True)
        with pytest.raises((ssl.SSLError, OSError, ConnectionError)):
            reader, writer = await broker.open_front(server.port, "sess-1", certificate=certificate)
            assert await reader.read(1) == b""
            raise ConnectionError("closed")
        assert api.attach_calls == []

    async def should_turn_away_a_certificate_with_a_name_that_is_not_allowed(self, proxy, broker, api, device):
        server = await proxy(front_allowed_names=["someone-else.test"])
        reader, writer = await broker.open_front(server.port, "sess-1")
        assert await reader.read(1) == b""
        assert api.attach_calls == []

    async def should_turn_away_a_header_that_is_not_ours(self, proxy, broker, api, device):
        server = await proxy()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=broker.authority.ca_file)
        context.load_cert_chain(*broker.front_certificate)
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", server.port, ssl=context, server_hostname=FRONT_NAME
        )
        writer.write(b"SSH-2.0-OpenSSH_9.9\r\n")
        await writer.drain()
        assert await reader.read(1) == b""
        assert api.attach_calls == []

    async def should_turn_away_a_header_with_a_session_id_of_other_characters(self, proxy, broker, api, device):
        server = await proxy()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=broker.authority.ca_file)
        context.load_cert_chain(*broker.front_certificate)
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", server.port, ssl=context, server_hostname=FRONT_NAME
        )
        writer.write(b"SESSION-RELAY/1 a b\n")
        await writer.drain()
        assert await reader.read(1) == b""
        assert api.attach_calls == []

    async def should_turn_away_a_connection_that_says_nothing(self, proxy, broker, api, device):
        server = await proxy(header_timeout_seconds=0.3)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=broker.authority.ca_file)
        context.load_cert_chain(*broker.front_certificate)
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", server.port, ssl=context, server_hostname=FRONT_NAME
        )
        assert await asyncio.wait_for(reader.read(1), 3) == b""

    async def should_not_warn_about_a_connection_that_goes_away_without_a_handshake(
        self, proxy, broker, api, device, caplog
    ):
        server = await proxy()
        with caplog.at_level(logging.DEBUG, logger="acex_session_proxy"):
            _, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.close()
            await until(lambda: any("without a handshake" in record.getMessage() for record in caplog.records))
        assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []
        assert api.attach_calls == []

    async def should_still_warn_about_a_certificate_from_another_authority(
        self, proxy, broker, api, device, tmp_path, caplog
    ):
        server = await proxy()
        other = Authority(tmp_path / "other" if (tmp_path / "other").mkdir() is None else tmp_path, "other-ca")
        certificate = other.issue("intruder", [BROKER_FRONT_NAME], client=True)
        with caplog.at_level(logging.WARNING, logger="acex_session_proxy"):
            with pytest.raises((ssl.SSLError, OSError, ConnectionError)):
                reader, writer = await broker.open_front(server.port, "sess-1", certificate=certificate)
                assert await reader.read(1) == b""
                raise ConnectionError("closed")
            await until(lambda: any("turned away" in record.getMessage() for record in caplog.records))

    async def should_take_the_session_only_from_the_header(self, proxy, broker, api, device):
        """The person's ssh user name is not used in broker mode: the header is what names the session."""
        server = await proxy()
        reader, writer = await broker.open_front(server.port, "sess-1")
        async with await ssh_over(reader, writer, username="some-other-session") as connection:
            process = await connection.create_process(term_type="xterm", encoding=None)
            await read_until(process, b"router#")
            process.stdin.write(b"exit\r")
            await process.wait_closed()
        assert api.attach_calls == ["sess-1"]

    async def should_serve_a_second_connection_for_the_same_session_its_own_way(self, proxy, broker, api, device):
        server = await proxy()
        first = await ssh_over(*await broker.open_front(server.port, "sess-1"))
        process = await first.create_process(term_type="xterm", encoding=None)
        await read_until(process, b"router#")
        second = await ssh_over(*await broker.open_front(server.port, "sess-1"))
        other = await second.create_process(term_type="xterm", encoding=None)
        assert b"already been used" in await other.stderr.read()
        second.close()
        process.stdin.write(b"exit\r")
        await process.wait_closed()
        first.close()


class TestCertificatesThatAreRenewed:
    async def should_use_a_certificate_that_was_replaced_for_the_next_connection(self, proxy, broker, api, device):
        server = await proxy()
        files = server._contexts._files
        first = server._contexts.get()
        assert server._contexts.get() is first
        replacement = broker.authority.issue("proxy-front", [FRONT_NAME], server=True)
        assert replacement[0] == files[0]
        assert server._contexts.get() is not first

    async def should_not_make_the_context_again_when_nothing_changed(self, proxy, broker, api, device):
        server = await proxy()
        assert server._contexts.get() is server._contexts.get()
