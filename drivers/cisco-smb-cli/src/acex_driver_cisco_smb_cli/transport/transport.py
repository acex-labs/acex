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
from acex_devkit.models.management_connection import ConnectionType

USER_NAME = re.compile(r"User Name:[ \t]*$")
PASSWORD = re.compile(r"Password:[ \t]*$")
PROMPT = re.compile(r"(?:^|[\r\n])([\w.\-]+[#>])[ \t]*$")
PAGER = re.compile(r"More: <space>")
# `switch#`, `switch(config)#`, `switch(config-if)#`. The name follows the hostname, which a configuration can change.
CONFIG_PROMPT = re.compile(r"[\r\n]([\w.\-]+)(\([\w\-]+\))?#[ \t]*$")
QUESTION = re.compile(r"\([Yy]/[Nn]\)[^\r\n]*$")
# A log message written into the session on its own, also after a prompt, which is then not printed again. The same
# messages listed by `show logging` have a colon before the `%` and are left alone.
LOG_MESSAGE = re.compile(r"\d{2}-[A-Z][a-z]{2}-\d{4} \d{2}:\d{2}:\d{2} %[\w-]+(?: [\w-]+)*: [^\r\n]*\r*\n\r?")
# The prompt after a banner is printed, erased and printed again.
REDRAW = re.compile(r"[^\r\n]*\r\x1b\[K")
# A banner's first line and its delimiter. The switch writes `^C` in its configuration and takes the one character `^`.
BANNER = re.compile(r"banner \S+ (\^C|\S)$")
# What the switch says about a line it has taken: the lines it can be said about, and the words.
NOTICES = (
    (re.compile(r"no "), re.compile(r"\d+ entr(?:y was|ies were) deleted")),
    (
        re.compile(r"no ip access-list "),
        re.compile(r"This action may cause a brief interruption of ACL/policy services\."),
    ),
    # Said of a default gateway that is already set; another address is added without a word.
    (re.compile(r"ip default-gateway "), re.compile(r"Entry already exists")),
    # The password is already this one. The line is not taken, so a privilege it changes stays as it was.
    (re.compile(r"username "), re.compile(r"Password cannot repeat current")),
)
# Settings the switch holds one value of and does not overwrite, also not with the value it has: the line, what the
# switch says to refuse it, and the line that clears the old value.
REPLACED = ((re.compile(r"ip domain name "), re.compile(r"Domain-name cannot be inserted\."), "no ip domain name"),)


class CiscoSMBTransport(Transport[str]):
    """SSH to Cisco Business firmware over asyncssh, one CLI session for everything.

    By default the switch lets any SSH client in without authenticating it and asks `User Name:` and `Password:`
    inside the session. With `ip ssh password-auth` it authenticates in SSH instead. The same login serves both: SSH
    is offered the password, and the questions are answered if they are asked.

    Errors never quote what the switch printed, which can hold the configuration and its secrets."""

    connection_types = {ConnectionType.ssh}

    PORT = 22
    CONNECT_TIMEOUT = 30
    COMMAND_TIMEOUT = 60
    CONFIG_TIMEOUT = 120
    QUIET = 0.3
    """How long the switch has said nothing before a line it gives no prompt after is taken as read."""
    BANNER_QUIET = 2.0
    """The same for a banner's first line, where a late refusal would have the banner's text taken as commands."""

    async def open(self) -> None:
        login = self.credential("userpass")
        username, password = login.fields["username"], login.fields["password"]
        try:
            self.conn = await asyncssh.connect(
                self.address,
                port=self.PORT,
                username=username,
                password=password,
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
            await asyncio.wait_for(self.log_in(username, password), self.CONNECT_TIMEOUT)
            await self.run("terminal datadump", self.COMMAND_TIMEOUT)
            # Without this a long line is redrawn in place at 80 columns, and its echo cannot be told from an answer.
            await self.run("terminal width 0", self.COMMAND_TIMEOUT)
        except TimeoutError as e:
            await self.close()
            raise ConnectionTimeout(f"{self.address} did not finish the login") from e
        except BaseException:
            await self.close()
            raise

    async def log_in(self, username: str, password: str) -> None:
        self.process = await self.conn.create_process(term_type="vt100", term_size=(200, 24), encoding=None)
        text = await self.read_until(USER_NAME, PROMPT)
        if USER_NAME.search(text):
            self.process.stdin.write(username.encode() + b"\r")
            await self.read_until(PASSWORD)
            self.process.stdin.write(password.encode() + b"\r")
            text = await self.read_until(USER_NAME, PROMPT)
            if USER_NAME.search(text):
                raise AuthenticationFailed(f"Authentication to {self.address} failed")
        self.prompt = PROMPT.search(text).group(1)
        if self.prompt.endswith(">"):
            raise PrivilegeFailed("The account has no privileged access: the prompt ends in '>'. Use privilege 15.")

    async def read_until(self, *patterns: re.Pattern) -> str:
        text = ""
        while not any(pattern.search(text) for pattern in patterns):
            chunk = await self.process.stdout.read(65536)
            if not chunk:
                raise DriverException(f"The device ended the session after {len(text)} characters")
            text = REDRAW.sub("", LOG_MESSAGE.sub("", text + chunk.decode("utf-8", errors="replace")))
        return text

    async def close(self) -> None:
        try:
            self.conn.close()
            await self.conn.wait_closed()
        except Exception:
            pass

    async def run(self, command: str, timeout: float) -> str:
        """The output of one command, without its echo and the prompt after it, and with plain line feeds."""
        self.process.stdin.write(command.encode() + b"\r")
        end = re.compile(rf"[\r\n]{re.escape(self.prompt)}[ \t]*$")
        try:
            text = await asyncio.wait_for(self.read_until(end, PAGER), timeout)
        except TimeoutError as e:
            raise ConnectionTimeout(f"{command} did not finish within {timeout:.0f} s") from e
        if PAGER.search(text):
            raise DriverException(f"The output of {command} was cut off by the pager")
        # The switch ends lines with a mix of one and two carriage returns, some of them after the line feed.
        lines = text.replace("\r", "").split("\n")[:-1]
        if lines and lines[0].rstrip().endswith(command):
            lines = lines[1:]
        return "".join(f"{line}\n" for line in lines)

    async def get_config(self) -> str:
        config = await self.run("show running-config", self.CONFIG_TIMEOUT)
        if not config.lstrip().startswith("config-file-header"):
            raise DriverException(
                f"The configuration does not begin with its header: {len(config)} characters received"
            )
        return config

    async def apply(self, payload: str) -> str:
        """Type the lines into configuration mode and stop at the first the switch does not take, so that no later
        line lands in another mode than it was written for. Nothing is saved to the startup configuration.

        The switch takes a line without a word. Not every refusal begins with `%` ("Password rejected - ..."), so
        any answer to a line counts as one, except the few notices it gives about lines it has taken."""
        steps = self.steps(payload)
        if not steps:
            return ""
        output, in_configuration = await self.configure("configure terminal")
        if not in_configuration:
            raise PrivilegeFailed("Login accepted, but the device did not enter configuration mode")
        try:
            for number, step in enumerate(steps, 1):
                at = f"line {number} of {len(steps)}"
                if len(step) > 1:
                    output += await self.banner(step, at)
                    continue
                reply, in_configuration = await self.configure(step[0])
                output += reply
                for setting, refusal, clear in REPLACED:
                    if setting.match(step[0]) and refusal.search(reply):
                        cleared, in_configuration = await self.configure(clear)
                        reply, in_configuration = await self.configure(step[0])
                        output += cleared + reply
                        if self.answered(clear, cleared):
                            raise DriverException(f"The device rejected clearing the old value before {at}")
                if QUESTION.search(reply):
                    raise DriverException(f"The device asked a question at {at}")
                if self.answered(step[0], reply):
                    raise DriverException(f"The device rejected {at} of the configuration")
                if not in_configuration and number < len(steps):
                    raise DriverException(f"{at.capitalize()} left configuration mode")
        finally:
            # `end` outside configuration mode would be an unknown command, and `exit` there would log out.
            if in_configuration and not QUESTION.search(output):
                await self.configure("end")
        return output

    @staticmethod
    def steps(payload: str) -> list[list[str]]:
        """The payload as what is typed at a time: one line, or a banner from its first line to its delimiter. A
        banner's lines are kept as they are, and one that would end it early is refused: what follows would be
        taken as commands."""
        lines = iter(payload.splitlines())
        steps = []
        for line in lines:
            line = line.strip()
            banner = BANNER.match(line)
            if not banner:
                if line and line != "!":
                    steps.append([line])
                continue
            written = banner.group(1)
            delimiter = "^" if written == "^C" else written
            step = [line.removesuffix(written) + delimiter]
            for text in lines:
                closes = text.rstrip().endswith(written)
                text = text.rstrip().removesuffix(written) if closes else text
                if delimiter in text:
                    raise DriverException("A banner holds its own delimiter")
                if closes:
                    steps.append([*step, *([text] if text else []), delimiter])
                    break
                step.append(text)
            else:
                raise DriverException("A banner is not closed by its delimiter")
        return steps

    async def banner(self, step: list[str], at: str) -> str:
        """Type a banner. The switch gives no prompt between its first line and the closing delimiter."""
        first, *text, closing = step
        self.process.stdin.write(first.encode() + b"\r")
        output = await self.settle(self.BANNER_QUIET)
        if CONFIG_PROMPT.search(output):
            raise DriverException(f"The device rejected {at} of the configuration")
        for line in text:
            self.process.stdin.write(line.encode() + b"\r")
            output += await self.settle(self.QUIET)
        reply, _ = await self.configure(closing)
        # The prompt is printed twice after a banner, and the second must not be left for the next line to read.
        return output + reply + await self.settle(self.QUIET)

    async def settle(self, quiet: float) -> str:
        """What the switch says until it has been silent for `quiet` seconds."""
        text = ""
        while True:
            try:
                chunk = await asyncio.wait_for(self.process.stdout.read(65536), quiet)
            except TimeoutError:
                return REDRAW.sub("", text).replace("\r", "")
            if not chunk:
                raise DriverException("The device ended the session")
            text = LOG_MESSAGE.sub("", text + chunk.decode("utf-8", errors="replace"))

    @staticmethod
    def answered(line: str, reply: str) -> bool:
        """Whether the switch said something about the line that means it did not take it: anything but the
        line's echo, once or again, its prompt and a known notice."""
        return any(
            said.strip()
            and not said.rstrip().endswith(line)
            and not any(after.match(line) and notice.fullmatch(said.strip()) for after, notice in NOTICES)
            for said in reply.split("\n")[:-1]
        )

    async def configure(self, line: str) -> tuple[str, bool]:
        """What the switch answered to one line, and whether it is still in configuration mode."""
        self.process.stdin.write(line.encode() + b"\r")
        try:
            text = await asyncio.wait_for(self.read_until(CONFIG_PROMPT, QUESTION), self.COMMAND_TIMEOUT)
        except TimeoutError as e:
            raise ConnectionTimeout(f"The device did not answer a line of {len(line)} characters") from e
        text = text.replace("\r", "")
        prompt = CONFIG_PROMPT.search(text)
        if prompt is None:
            return text, True
        self.prompt = f"{prompt.group(1)}#"
        return text, prompt.group(2) is not None

    async def execute(self, request: list[str]) -> list[str]:
        return [await self.run(command, self.COMMAND_TIMEOUT) for command in request]
