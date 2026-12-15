import asyncio
import re

import asyncssh
from acex_devkit.drivers import Transport
from acex_devkit.exceptions import (
    AuthenticationFailed,
    ConnectionTimeout,
    DriverException,
    HostUnreachable,
    PrivilegeFailed,
    SshAlgorithmMismatch,
)
from acex_devkit.exceptions import ConnectionError as DeviceConnectionError
from acex_devkit.models.management_connection import ConnectionType

# `ibos> `, `ibos# `, `ibos(config)# `, `ibos(config-if-eth)# `. The name follows the hostname.
PROMPT = re.compile(r"(?:^|[\r\n])([\w.\-@]+)(\([\w\-]+\))?([>#]) ?$")
PASSWORD = re.compile(r"[Pp]assword: ?$")
# `%-ERR: show nonsense`, followed by a line with carets under what was wrong.
ERROR = re.compile(r"^%", re.MULTILINE)


class WaystreamIBOSTransport(Transport[str]):
    """SSH to iBOS over asyncssh, one CLI session for everything.

    The account lands in user mode unless it has privilege admin, and the configuration is read in admin mode, so
    `enable` is typed. Where an enable secret is set, it is taken from a `privilege_escalation` credential.

    Errors never quote what the switch printed, which can hold the configuration and its secrets."""

    connection_types = {ConnectionType.ssh}

    PORT = 22
    CONNECT_TIMEOUT = 30
    COMMAND_TIMEOUT = 60
    CONFIG_TIMEOUT = 120

    async def open(self) -> None:
        login = self.credential("userpass")
        try:
            self.conn = await asyncssh.connect(
                self.address,
                port=self.PORT,
                username=login.fields["username"],
                password=login.fields["password"],
                client_keys=None,
                agent_path=None,
                known_hosts=None,
                connect_timeout=self.CONNECT_TIMEOUT,
            )
        except asyncssh.PermissionDenied as e:
            raise AuthenticationFailed(f"Authentication to {self.address} failed") from e
        except asyncssh.KeyExchangeFailed as e:
            raise SshAlgorithmMismatch(f"No SSH algorithm in common with the device: {e}") from e
        except TimeoutError as e:
            raise ConnectionTimeout(f"Connection to {self.address} timed out") from e
        except (OSError, asyncssh.Error) as e:
            raise HostUnreachable(f"Could not connect to the device: {e}") from e
        try:
            await asyncio.wait_for(self.log_in(), self.CONNECT_TIMEOUT)
        except TimeoutError as e:
            await self.close()
            raise ConnectionTimeout(f"{self.address} did not finish the login") from e
        except (OSError, asyncssh.Error) as e:
            await self.close()
            raise HostUnreachable(f"Could not open a session on the device: {e}") from e
        except BaseException:
            await self.close()
            raise

    async def log_in(self) -> None:
        self.process = await self.conn.create_process(term_type="vt100", term_size=(200, 24), encoding=None)
        found = PROMPT.search(await self.read_until(PROMPT))
        if found.group(3) == ">":
            found = await self.enable()
        self.name = found.group(1)
        # No line is wrapped, and no output waits for a keypress. Firmware before 6.3.10 has no pager command and
        # answers with an error, which is left alone: there the pager can't be turned on either.
        await self.run("terminal width 65535", self.COMMAND_TIMEOUT)
        await self.run("terminal no pager", self.COMMAND_TIMEOUT)

    async def enable(self) -> re.Match:
        self.send("enable")
        text = await self.read_until(PROMPT, PASSWORD)
        if PASSWORD.search(text):
            secret = self.credential("privilege_escalation", required=False)
            if secret is None:
                raise AuthenticationFailed(f"{self.address} asks for an enable password: add a privilege_escalation")
            self.send(secret.fields["password"])
            text = await self.read_until(PROMPT, PASSWORD)
        found = PROMPT.search(text)
        if found is None or found.group(3) != "#":
            raise AuthenticationFailed(f"{self.address} did not accept the enable password")
        return found

    def send(self, line: str) -> None:
        try:
            self.process.stdin.write(line.encode() + b"\r")
        except (OSError, asyncssh.Error) as e:
            raise DeviceConnectionError(f"The connection to {self.address} was lost: {e}") from e

    async def read_until(self, *patterns: re.Pattern) -> str:
        text = ""
        while not any(pattern.search(text) for pattern in patterns):
            try:
                chunk = await self.process.stdout.read(65536)
            except (OSError, asyncssh.Error) as e:
                raise DeviceConnectionError(f"The connection to {self.address} was lost: {e}") from e
            if not chunk:
                raise DeviceConnectionError(f"The device ended the session after {len(text)} characters")
            text += chunk.decode("utf-8", errors="replace")
        return text

    async def close(self) -> None:
        try:
            self.conn.close()
            await self.conn.wait_closed()
        except Exception:
            pass

    async def run(self, command: str, timeout: float) -> str:
        """The output of one command, without its echo and the prompt after it, and with plain line feeds."""
        self.send(command)
        end = re.compile(rf"[\r\n]{re.escape(self.name)}[>#] ?$")
        try:
            text = await asyncio.wait_for(self.read_until(end), timeout)
        except TimeoutError as e:
            raise ConnectionTimeout(f"{command} did not finish within {timeout:.0f} s") from e
        lines = text.replace("\r", "").split("\n")[:-1]
        if lines and lines[0].rstrip().endswith(command):
            lines = lines[1:]
        return "".join(f"{line}\n" for line in lines)

    async def get_config(self) -> str:
        config = await self.run("show running-config", self.CONFIG_TIMEOUT)
        if not config.startswith("! version ") or not config.rstrip().endswith("!end"):
            raise DriverException(f"The configuration is not whole: {len(config)} characters received")
        return config

    async def apply(self, payload: str) -> str:
        """Type the lines into configuration mode and stop at the first the switch says anything about, so that no
        later line lands in another mode than it was written for. Changes are live at once; nothing is written to
        the startup configuration."""
        lines = [line.strip() for line in payload.splitlines() if line.strip() not in ("", "!")]
        if not lines:
            return ""
        output, context = await self.configure("configure terminal")
        if context is None:
            raise PrivilegeFailed("Login accepted, but the device did not enter configuration mode")
        try:
            for number, line in enumerate(lines, 1):
                at = f"line {number} of {len(lines)}"
                # `exit` at the configuration root leaves configuration mode, and once more logs out.
                if line == "exit" and context == "(config)":
                    continue
                reply, context = await self.configure(line)
                output += reply
                if self.answered(line, reply):
                    raise DriverException(f"The device rejected {at} of the configuration")
                if context is None:
                    raise DriverException(f"{at.capitalize()} left configuration mode")
        finally:
            if context is not None:
                await self.configure("end")
        return output

    async def configure(self, line: str) -> tuple[str, str | None]:
        """What the switch answered to one line, and the configuration context it is in afterwards: `(config)`,
        `(config-if-eth)`, or None outside configuration mode."""
        self.send(line)
        try:
            text = await asyncio.wait_for(self.read_until(PROMPT), self.COMMAND_TIMEOUT)
        except TimeoutError as e:
            raise ConnectionTimeout(f"The device did not answer a line of {len(line)} characters") from e
        found = PROMPT.search(text)
        self.name = found.group(1)
        return text.replace("\r", ""), found.group(2)

    @staticmethod
    def answered(line: str, reply: str) -> bool:
        """Whether the switch said something about the line: an error, or anything but its echo and the prompt."""
        said = [text for text in reply.split("\n")[:-1] if text.strip() and not text.rstrip().endswith(line)]
        return bool(ERROR.search(reply) or said)

    async def execute(self, request: list[str]) -> list[str]:
        return [await self.run(command, self.COMMAND_TIMEOUT) for command in request]
