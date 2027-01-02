"""One person's session: the SSH connection of the person ends here, the device is logged in to with the stored login,
and what is typed is written down on the way."""

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

import asyncssh

from acex_session_proxy import back, device, header
from acex_session_proxy.api import ApiUnavailable, AttachRefused, SessionApi
from acex_session_proxy.link import Link
from acex_session_proxy.masking import mask
from acex_session_proxy.recorder import LineAssembler, RecordSink
from acex_session_proxy.settings import ProxySettings
from acex_session_proxy.tls import Reloading

logger = logging.getLogger("acex_session_proxy")

#: The extended data type of what goes to the person's error output.
STDERR = asyncssh.EXTENDED_DATA_STDERR
#: How long the rest of the typed lines may take to be written when a session is over, in seconds. A call to ACEX that
#: fails is tried again until then.
FLUSH_AT_END = 20.0
#: The same when the session ended because the lines could not be written: ACEX has not answered for the whole window
#: by then, so it is tried a moment more.
FLUSH_AFTER_FAILURE = 1.0
#: How long before the end of the certificate the person is warned, in seconds.
WARN_BEFORE_END = 60
#: How close to the end of the certificate a link that ends counts as ended by the certificate, in seconds. The broker
#: cuts the session when the certificate ends, a moment before the timer here runs out.
CERTIFICATE_END_GRACE = 5.0
#: What the person is told when the certificate ends the session.
CERTIFICATE_RAN_OUT = "The session ended: the certificate of the session ran out."
#: What the person's `ssh` exits with when nothing says how a command ended, as OpenSSH does.
NO_STATUS = 255
#: How much the person may send before the device is logged in to, in bytes. It is held until then.
MAX_EARLY_BYTES = 256 * 1024


@dataclass
class Services:
    """What every session needs and shares."""

    settings: ProxySettings
    api: SessionApi
    host_key: asyncssh.SSHKey
    back_contexts: Reloading | None = None
    #: How often a session looks at its clock, in seconds.
    tick: float = 1.0
    sessions: set = field(default_factory=set)


class PersonServer(asyncssh.SSHServer):
    """The SSH server the person's ssh talks to. It asks for no login: who the person is was settled by the broker, and
    the session id in the header is what lets them in."""

    def __init__(self, relay: "Relay"):
        self.relay = relay

    def begin_auth(self, username: str) -> bool:
        if self.relay.services.settings.mode == "local":
            # The session is named by the user name, and there is no broker to have said so.
            if not header.SESSION_ID.fullmatch(username):
                return True
            self.relay.session_id = username
        return False

    def session_requested(self):
        if self.relay.channel_taken:
            raise asyncssh.ChannelOpenError(asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED, "one session at a time")
        self.relay.channel_taken = True
        return PersonChannel(self.relay)

    def connection_lost(self, exc) -> None:
        self.relay.end("person_left")


class PersonChannel(asyncssh.SSHServerSession):
    def __init__(self, relay: "Relay"):
        self.relay = relay
        self.chan: asyncssh.SSHServerChannel | None = None

    def connection_made(self, chan) -> None:
        self.chan = chan
        self.relay.person = chan

    def pty_requested(self, term_type, term_size, term_modes) -> bool:
        self.relay.pty = (term_type, term_size, term_modes)
        return True

    def shell_requested(self) -> bool:
        self._wait_for_the_device()
        self.relay.begin(None)
        return True

    def exec_requested(self, command) -> bool:
        self._wait_for_the_device()
        self.relay.begin(command)
        return True

    def _wait_for_the_device(self) -> None:
        """Stop reading what the person sends until the device is there. A pause made inside the handler that answers
        the request does not hold, because the library starts reading again when the handler has returned, so it is
        made right after. What comes in between is held by the relay."""
        asyncio.get_running_loop().call_soon(self._pause)

    def _pause(self) -> None:
        with contextlib.suppress(Exception):
            self.chan.pause_reading()

    def data_received(self, data, datatype) -> None:
        self.relay.from_person(data, datatype)

    def eof_received(self) -> bool:
        self.relay.person_eof()
        return True

    def terminal_size_changed(self, width, height, pixwidth, pixheight) -> None:
        self.relay.resize(width, height, pixwidth, pixheight)

    def signal_received(self, signal) -> None:
        self.relay.forward_signal(signal)

    def break_received(self, msec) -> bool:
        self.relay.forward_break(msec)
        return True

    def pause_writing(self) -> None:
        self.relay.pause_device_reading()

    def resume_writing(self) -> None:
        self.relay.resume_device_reading()

    def connection_lost(self, exc) -> None:
        self.relay.end("person_left")


class DeviceChannel(asyncssh.SSHClientSession):
    def __init__(self, relay: "Relay"):
        self.relay = relay

    def connection_made(self, chan) -> None:
        self.relay.device_chan = chan

    def data_received(self, data, datatype) -> None:
        self.relay.from_device(data, datatype)

    def eof_received(self) -> bool:
        self.relay.device_eof()
        return True

    def exit_status_received(self, status) -> None:
        self.relay.exit_status = status

    def pause_writing(self) -> None:
        self.relay.pause_person_reading()

    def resume_writing(self) -> None:
        self.relay.resume_person_reading()

    def connection_lost(self, exc) -> None:
        self.relay.link_ended(person=False)


class Relay:
    """Everything about one session, from the person's connection to the last record written. `run` returns when the
    session is over."""

    def __init__(self, services: Services):
        self.services = services
        self.session_id: str | None = None
        self.done = asyncio.Event()
        self.reason: str | None = None
        self.message: str | None = None

        self.person_conn: asyncssh.SSHServerConnection | None = None
        self.person: asyncssh.SSHServerChannel | None = None
        self.pty: tuple | None = None
        self.channel_taken = False

        self.device_conn: asyncssh.SSHClientConnection | None = None
        self.device_chan: asyncssh.SSHClientChannel | None = None
        self.exit_status: int | None = None

        self.front: Link | None = None
        self.back: Link | None = None
        self.sink: RecordSink | None = None
        self.assembler = LineAssembler()
        self.attached = False
        self.hostname = ""
        self.expires_at: datetime | None = None

        #: What the person sent before the device channel was there, and whether the end of their input came too.
        self._early: list[tuple[bytes, object]] = []
        self._early_bytes = 0
        self._early_eof = False

        self._loop = asyncio.get_running_loop()
        self._last_input = self._loop.time()
        self._warned = False
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error(f"session {self.session_id}: a step failed", exc_info=task.exception())
            self.end("internal_error", "The session ended: the session proxy failed.")

    def link_ended(self, *, person: bool) -> None:
        """The connection of the person or of the device ended. Just before the end of the certificate it is the broker
        cutting the session, and that is what is written down, not that the device or the person left."""
        if self._certificate_is_ending():
            self.end("certificate_ended", CERTIFICATE_RAN_OUT)
        else:
            self.end("person_left" if person else "device_closed")

    def _certificate_is_ending(self) -> bool:
        if self.expires_at is None:
            return False
        return (self.expires_at - datetime.now(UTC)).total_seconds() <= CERTIFICATE_END_GRACE

    def end(self, reason: str, message: str | None = None) -> None:
        """Ask for the session to end. The first reason is the one that counts."""
        if self.reason is None:
            self.reason = reason
            self.message = message
            self.done.set()

    async def run(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, session_id: str | None) -> None:
        self.session_id = session_id
        self.front = Link(reader, writer)
        try:
            sock = await self.front.start()
            self._spawn(self._follow(self.front))
            await self._serve_person(sock)
            await self.done.wait()
        finally:
            await asyncio.shield(self._teardown())

    async def _serve_person(self, sock) -> None:
        """Start the SSH server on the person's stream, unless the stream ends first."""

        async def connect() -> asyncssh.SSHServerConnection:
            return await asyncssh.connect_reverse(
                sock=sock,
                server_factory=lambda: PersonServer(self),
                server_host_keys=[self.services.host_key],
                encoding=None,
                login_timeout=self.services.settings.header_timeout_seconds * 3,
                keepalive_interval=30,
                agent_forwarding=False,
                x11_forwarding=False,
                max_sessions=1,
            )

        connecting = asyncio.ensure_future(connect())
        ended = asyncio.ensure_future(self.done.wait())
        try:
            await asyncio.wait({connecting, ended}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ended.cancel()
        if not connecting.done():
            connecting.cancel()
            return
        try:
            self.person_conn = connecting.result()
        except (asyncssh.Error, OSError):
            self.end("person_left")
            return
        self._spawn(self._watch())

    async def _follow(self, link: Link) -> None:
        await link.ended.wait()
        self.link_ended(person=link is self.front)

    def begin(self, command: str | None) -> None:
        """The person asked for a shell or a command: take the session, log in to the device and start."""
        self._spawn(self._open(command))

    async def _open(self, command: str | None) -> None:
        services = self.services
        settings = services.settings
        if self.session_id is None:
            return self.end("attach_failed", "The session proxy was not told which session this is.")
        try:
            attach = await services.api.attach(self.session_id)
        except AttachRefused as exc:
            return self.end("attach_failed", str(exc))
        except ApiUnavailable as exc:
            logger.warning(f"could not take a session: {exc}")
            return self.end("attach_failed", "The session proxy could not reach ACEX.")
        self.attached = True
        self.hostname = attach.hostname
        self.expires_at = attach.expires_at if attach.expires_at.tzinfo else attach.expires_at.replace(tzinfo=UTC)
        session_id = self.session_id
        self.sink = RecordSink(
            lambda records: services.api.record(session_id, records),
            window_seconds=settings.record_window_seconds,
            window_bytes=settings.record_window_bytes,
            flush_seconds=settings.record_flush_seconds,
        )
        self._spawn(self.sink.run(self._record_failed))
        if command is not None:
            self.sink.add(mask(command))
        if self.pty is not None:
            self._tell(f"Connecting to {attach.hostname} through the session proxy.")

        sock = None
        if settings.mode == "broker":
            try:
                reader, writer = await back.dial(settings, services.back_contexts, session_id)
            except back.BrokerRefused as exc:
                return self.end("broker_error", back.explain(exc.reason))
            self.back = Link(reader, writer)
            sock = await self.back.start()
            self._spawn(self._follow(self.back))
        try:
            self.device_conn = await device.connect(attach, settings, sock=sock)
        except device.DeviceLoginRefused as exc:
            logger.info(f"session {session_id}: {exc}")
            return self.end("device_login_refused", f"{attach.hostname}: {exc}.")
        del attach  # the login is not needed any more

        pty = self.pty
        try:
            self.device_chan, _ = await self.device_conn.create_session(
                lambda: DeviceChannel(self),
                command=command,
                request_pty=pty is not None,
                term_type=pty[0] if pty else None,
                term_size=pty[1] if pty else None,
                term_modes=pty[2] if pty else None,
                encoding=None,
            )
        except (asyncssh.Error, OSError) as exc:
            logger.info(f"session {session_id}: the device did not open a channel ({type(exc).__name__})")
            return self.end("device_closed", f"{self.hostname} did not open a session.")
        self._last_input = self._loop.time()
        self._replay_early_input()
        if self.person is not None:
            self.person.resume_reading()

    async def _record_failed(self, why: str) -> None:
        logger.warning(f"session {self.session_id}: {why}")
        self.end("record_failed", "The session ended: what you type can no longer be written down.")

    async def _watch(self) -> None:
        idle = self.services.settings.idle_seconds
        while not self.done.is_set():
            await asyncio.sleep(self.services.tick)
            if self.expires_at is not None:
                left = (self.expires_at - datetime.now(UTC)).total_seconds()
                if left <= 0:
                    return self.end("certificate_ended", CERTIFICATE_RAN_OUT)
                if left <= WARN_BEFORE_END and not self._warned:
                    self._warned = True
                    self._tell(f"The session ends in {int(left)} seconds, when its certificate runs out.")
            if self._loop.time() - self._last_input > idle:
                return self.end("idle", f"The session ended: nothing was typed for {max(1, round(idle / 60))} minutes.")
            if self.sink is not None and self.sink.failed:
                return await self._record_failed(self.sink.failed)

    def _tell(self, text: str) -> None:
        if self.person is not None and not self.done.is_set():
            with contextlib.suppress(Exception):
                self.person.write(f"\r\n{text}\r\n".encode(), STDERR)

    def _replay_early_input(self) -> None:
        """Give the device what the person sent while it was being logged in to, as if it had just been typed, so that
        it is written down too, and then the end of their input."""
        early, self._early = self._early, []
        for data, datatype in early:
            self.from_person(data, datatype)
        if self._early_eof:
            self.person_eof()

    def _hold(self, data: bytes, datatype) -> None:
        if self._early_bytes + len(data) > MAX_EARLY_BYTES:
            return self.end(
                "input_too_early", "The session ended: more was sent before the login to the device was done than fits."
            )
        self._early.append((data, datatype))
        self._early_bytes += len(data)

    def from_person(self, data: bytes, datatype) -> None:
        if self.done.is_set():
            return
        if self.device_chan is None:
            return self._hold(data, datatype)
        self._last_input = self._loop.time()
        if self.sink is not None:
            for line in self.assembler.feed(data):
                self.sink.add(line)
            if self.sink.failed:
                # What is typed is no longer written down: nothing more goes to the device.
                self.end("record_failed", "The session ended: what you type can no longer be written down.")
                return
        self.device_chan.write(data)

    def from_device(self, data: bytes, datatype) -> None:
        if self.done.is_set() or self.person is None:
            return
        if datatype is None:
            self.assembler.note_output(data)
        self.person.write(data, datatype)

    def person_eof(self) -> None:
        if self.done.is_set():
            return
        if self.device_chan is None:
            self._early_eof = True
            return
        with contextlib.suppress(Exception):
            self.device_chan.write_eof()

    def device_eof(self) -> None:
        if self.person is not None and not self.done.is_set():
            with contextlib.suppress(Exception):
                self.person.write_eof()

    def resize(self, width: int, height: int, pixwidth: int, pixheight: int) -> None:
        if self.device_chan is not None and not self.done.is_set():
            with contextlib.suppress(Exception):
                self.device_chan.change_terminal_size(width, height, pixwidth, pixheight)

    def forward_signal(self, signal: str) -> None:
        if self.device_chan is not None and not self.done.is_set():
            with contextlib.suppress(Exception):
                self.device_chan.send_signal(signal)

    def forward_break(self, msec: int) -> None:
        if self.device_chan is not None and not self.done.is_set():
            with contextlib.suppress(Exception):
                self.device_chan.send_break(msec)

    def pause_device_reading(self) -> None:
        if self.device_chan is not None:
            self.device_chan.pause_reading()

    def resume_device_reading(self) -> None:
        if self.device_chan is not None:
            self.device_chan.resume_reading()

    def pause_person_reading(self) -> None:
        if self.person is not None:
            self.person.pause_reading()

    def resume_person_reading(self) -> None:
        if self.person is not None:
            self.person.resume_reading()

    def _status_for_the_person(self, reason: str) -> int:
        """What the person's `ssh` exits with. The status of the device when it gave one. Success when the device ended
        the session by itself, as `exit` does on a device that gives no status, and when the person left. Otherwise
        the session was ended here (refused, a login that failed, the record, the time) and a command may never have
        run, so 255, as OpenSSH answers when it has no status."""
        if self.exit_status is not None:
            return self.exit_status
        if reason in ("device_closed", "person_left") and not self.message:
            return 0
        return NO_STATUS

    async def _teardown(self) -> None:
        """Tell the person why, cut both connections, write the rest of the lines and say the session is over."""
        reason = self.reason or "person_left"
        if self.message and self.person is not None:
            with contextlib.suppress(Exception):
                self.person.write(f"\r\n{self.message}\r\n".encode(), STDERR)
        if self.person is not None:
            with contextlib.suppress(Exception):
                self.person.exit(self._status_for_the_person(reason))
                # The status and the end of the channel have to reach the person before the connection is cut.
                await asyncio.wait_for(self.person.wait_closed(), 2)
        for task in list(self._tasks):
            task.cancel()
        await self._close_connections()
        if self.attached and self.session_id is not None:
            told = reason
            time_to_finish = FLUSH_AFTER_FAILURE if reason == "record_failed" else FLUSH_AT_END
            if self.sink is not None and not await self.sink.finish(time_to_finish):
                logger.warning(
                    f"session {self.session_id}: {self.sink.unacknowledged} typed lines could not be written, "
                    f"and the session ended for {reason}"
                )
                if reason != "record_failed":
                    # ACEX would otherwise hold a session that looks whole and lacks its last lines.
                    told = "record_incomplete"
            try:
                await self.services.api.close(self.session_id, told)
            except ApiUnavailable as exc:
                logger.warning(f"session {self.session_id}: could not say it ended ({exc})")
        logger.info(f"session {self.session_id or '-'} ended: {reason}")

    async def _close_connections(self) -> None:
        for connection in (self.person_conn, self.device_conn):
            if connection is not None:
                connection.close()
        for connection in (self.person_conn, self.device_conn):
            if connection is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(connection.wait_closed(), 3)
        for link in (self.back, self.front):
            if link is not None:
                await link.close()
