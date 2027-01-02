"""Stand-ins for the parts the proxy talks to: a device that speaks SSH, and the three calls of the ACEX API."""

import asyncio
from datetime import UTC, datetime, timedelta

import asyncssh
from acex_devkit.models.ssh_session import SshSessionAttach, SshSessionLogin, SshSessionRecord
from acex_session_proxy.api import ApiUnavailable, AttachRefused


class FakeDevice:
    """A device with one login. It prints a prompt, keeps the lines it is given and answers `enable` with a password
    prompt that does not echo."""

    def __init__(self, username: str = "admin", password: str = "s3cret-login", hostname: str = "router"):
        self.username = username
        self.password = password
        self.hostname = hostname
        self.logins: list[tuple[str, str]] = []
        self.lines: list[str] = []
        self.secrets: list[str] = []
        self.commands: list[str] = []
        self.terminal_sizes: list[tuple[int, int]] = []
        self.port = 0
        self._server: asyncssh.SSHAcceptor | None = None

    @property
    def target(self) -> str:
        return f"127.0.0.1:{self.port}"

    async def start(self) -> "FakeDevice":
        device = self

        class Login(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return True

            def validate_password(self, username, password):
                device.logins.append((username, password))
                return username == device.username and password == device.password

        self._server = await asyncssh.create_server(
            Login,
            "127.0.0.1",
            0,
            server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
            process_factory=self._handle,
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, process) -> None:
        if process.command is not None:
            self.commands.append(process.command)
            process.stdout.write(f"ran {process.command}\r\n")
            process.exit(3 if process.command == "fail" else 0)
            return
        width, height, _, _ = process.get_terminal_size() or (0, 0, 0, 0)
        self.terminal_sizes.append((width, height))
        process.stdout.write(f"Welcome to {self.hostname}\r\n")
        while True:
            process.stdout.write(f"{self.hostname}#")
            try:
                line = await process.stdin.readline()
            except asyncssh.TerminalSizeChanged as change:
                self.terminal_sizes.append((change.width, change.height))
                continue
            if not line:
                break
            line = line.strip()
            self.lines.append(line)
            if line == "exit":
                break
            if line == "enable":
                process.channel.set_echo(False)
                process.stdout.write("Password: ")
                secret = await process.stdin.readline()
                process.channel.set_echo(True)
                self.secrets.append(secret.strip())
                process.stdout.write("\r\n")
                continue
            process.stdout.write(f"% {line}\r\n")
        process.exit(0)


class FakeApi:
    """The three calls of the ACEX API, kept in memory."""

    def __init__(self, device: FakeDevice, *, session_id: str = "sess-1", expires_in: float = 600):
        self.device = device
        self.session_id = session_id
        self.expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)
        self.attach_calls: list[str] = []
        self.records: list[SshSessionRecord] = []
        self.closed: list[tuple[str, str]] = []
        self.refuse_with: str | None = None
        self.unavailable = False
        self.record_fails = False
        self.private_key: str | None = None
        #: The password the API holds for the node, when it is not the one the device has.
        self.password: str | None = None
        self.taken: set[str] = set()

    async def attach(self, session_id: str) -> SshSessionAttach:
        self.attach_calls.append(session_id)
        if self.unavailable:
            raise ApiUnavailable("down")
        if self.refuse_with:
            raise AttachRefused(self.refuse_with)
        if session_id != self.session_id:
            raise AttachRefused("There is no such session.")
        if session_id in self.taken:
            raise AttachRefused("This session has already been used.")
        self.taken.add(session_id)
        login = SshSessionLogin(
            credential_id=1,
            credential_name="lab",
            credential_type="ssh_key" if self.private_key else "userpass",
            username=self.device.username,
            password=None if self.private_key else (self.password or self.device.password),
            private_key=self.private_key,
        )
        return SshSessionAttach(
            session_id=session_id,
            actor="alice",
            node_id=7,
            hostname=self.device.hostname,
            target=self.device.target,
            expires_at=self.expires_at,
            login=login,
        )

    async def record(self, session_id: str, records: list[SshSessionRecord]) -> int:
        if self.record_fails:
            raise ApiUnavailable("down")
        known = {record.seq for record in self.records}
        self.records.extend(record for record in records if record.seq not in known)
        stored = 0
        for seq in sorted({record.seq for record in self.records}):
            if seq != stored + 1:
                break
            stored = seq
        return stored

    async def close(self, session_id: str, reason: str) -> None:
        self.closed.append((session_id, reason))

    @property
    def lines(self) -> list[str]:
        return [record.line for record in sorted(self.records, key=lambda record: record.seq)]


async def until(condition, timeout: float = 5.0) -> None:
    """Wait for a condition that another task makes true."""
    end = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("it did not happen in time")
        await asyncio.sleep(0.02)
