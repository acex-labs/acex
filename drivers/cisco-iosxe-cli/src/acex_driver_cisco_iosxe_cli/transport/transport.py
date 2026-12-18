import asyncio
import logging
import re
from copy import deepcopy

from acex_devkit.drivers import Transport
from acex_devkit.exceptions import (
    AuthenticationFailed,
    ConnectionTimeout,
    HostUnreachable,
    PrivilegeFailed,
    SshAlgorithmMismatch,
)
from acex_devkit.models.management_connection import ConnectionType
from asyncssh import KeyExchangeFailed
from scrapli.driver.core import AsyncIOSXEDriver
from scrapli.driver.core.cisco_iosxe.base_driver import PRIVS
from scrapli.exceptions import ScrapliAuthenticationFailed, ScrapliPrivilegeError, ScrapliTimeout

log = logging.getLogger(__name__)

# What a device prints when command authorization refuses a command; scrapli does not count it as failed.
AUTHORIZATION_REFUSED = ("Command authorization failed", "% Authorization failed")

# The VLANs every switch holds, VLAN 1 and the media VLANs (fddi, token ring); the device refuses to delete them.
DEFAULT_VLANS = frozenset({1, *range(1002, 1006)})


def authorization_refused(output: str) -> bool:
    """Whether the device answered with its refusal and nothing else."""
    return output.strip().startswith(AUTHORIZATION_REFUSED)


def tolerant_privilege_levels() -> dict:
    """scrapli's IOS-XE prompts, also accepted with one space after them. NX-OS prints `switch# `."""
    levels = deepcopy(PRIVS)
    for level in levels.values():
        for end in ("#$", ">$"):
            if level.pattern.endswith(end):
                level.pattern = level.pattern[:-1] + r"\s?$"
    return levels


class CiscoIOSXETransport(Transport[str]):
    """SSH to Cisco IOS / IOS-XE via scrapli. Payloads are CLI text, one command per line."""

    connection_types = {ConnectionType.ssh}

    PORT = 22

    # Legacy KEX/ciphers for older IOS devices that don't support modern algorithms. The CBC ciphers are appended
    # after asyncssh's defaults, so a device that speaks a modern cipher still gets one and CBC is only a fallback.
    LEGACY_ASYNCSSH_OPTIONS = {
        "kex_algs": [
            "diffie-hellman-group-exchange-sha256",
            "diffie-hellman-group-exchange-sha1",
            "diffie-hellman-group14-sha256",
            "diffie-hellman-group14-sha1",
            "diffie-hellman-group1-sha1",
        ],
        "encryption_algs": "+aes256-cbc,aes192-cbc,aes128-cbc,3des-cbc",
    }

    async def open(self) -> None:
        login = self.credential("userpass")
        enable = self.credential("privilege_escalation", required=False)
        self.conn = AsyncIOSXEDriver(
            host=self.address,
            auth_username=login.fields["username"],
            auth_password=login.fields["password"],
            auth_secondary=(enable.fields["password"] if enable else login.fields["password"]),
            auth_strict_key=False,
            port=self.PORT,
            timeout_socket=30,
            timeout_ops=120,
            transport="asyncssh",
            transport_options={"asyncssh": self.LEGACY_ASYNCSSH_OPTIONS},
            privilege_levels=tolerant_privilege_levels(),
        )
        try:
            await self.conn.open()
        except ScrapliAuthenticationFailed as e:
            if isinstance(e.__cause__, asyncio.TimeoutError):
                raise ConnectionTimeout(f"Connection to {self.address} timed out") from e
            raise AuthenticationFailed(f"Authentication to {self.address} failed") from e
        except (ScrapliTimeout, TimeoutError) as e:
            raise ConnectionTimeout(f"Connection to {self.address} timed out") from e
        except ScrapliPrivilegeError as e:
            raise PrivilegeFailed(f"Login accepted, but not the privilege level needed: {e}") from e
        except KeyExchangeFailed as e:
            raise SshAlgorithmMismatch(f"No SSH algorithm in common with the device: {e}") from e
        except OSError as e:
            raise HostUnreachable(f"Could not connect to the device: {e}") from e

    async def close(self) -> None:
        try:
            await self.conn.close()
        except Exception:
            pass

    async def get_config(self) -> str:
        config = (await self.conn.send_command("show running-config", timeout_ops=120)).result
        if authorization_refused(config):
            raise PrivilegeFailed("Login accepted, but command authorization refused 'show running-config'")

        vtp_additions: list[str] = []
        vlan_additions: list[str] = []

        try:
            vtp_output = (await self.conn.send_command("show vtp status", timeout_ops=30)).result
            vtp_additions = self.vtp_config(vtp_output) if vtp_output else []
        except Exception:
            log.exception("Could not run 'show vtp status' on %s; VTP config will be missing", self.address)
            # return config
        try:
            vlan_output = (await self.conn.send_command("show vlan brief", timeout_ops=30)).result
            vlan_additions = self.vlan_config(vlan_output) if vlan_output else []
        except Exception:
            log.exception("Could not run 'show vlan brief' on %s; VLAN config will be missing", self.address)
            # return config

        added_config = "\n".join(part for part in (config.rstrip(), *vtp_additions, *vlan_additions) if part)
        return added_config

    @staticmethod
    def vtp_config(output: str) -> list[str]:
        def find(pattern: str) -> str | None:
            match = re.search(pattern, output, re.IGNORECASE | re.MULTILINE)
            return match.group(1).strip() if match else None

        lines = []
        domain_name = find(r"^VTP Domain Name\s*:\s*(.*?)\s*$")
        mode = find(r"VTP Operating Mode[ \t]+:[ \t]+(?:primary[ \t]+)?(client|server|transparent|off)[ \t\r]*$")
        version = find(r"VTP version running\s+:\s+(\d+)")

        if domain_name:
            lines.append(f"vtp domain {domain_name}")
        if mode and mode.casefold() in {"server", "client", "transparent", "off"}:
            lines.append(f"vtp mode {mode.casefold()}")
        if version in {"1", "2", "3"}:
            lines.append(f"vtp version {version}")
        return lines

    # Output will be converted to VLAN configuration commands, e.g.:
    # 1    default    ...
    # 2    VLAN2      ...
    # becomes:
    # vlan 1
    #  name default
    # vlan 2
    #  name VLAN2
    @staticmethod
    def vlan_config(output: str) -> list[str]:
        lines = []
        for match in re.finditer(r"^(\d+)\s+(\S+)\s+.*$", output, re.MULTILINE):
            vlan_id, vlan_name = match.groups()
            if int(vlan_id) in DEFAULT_VLANS:
                continue
            lines.append(f"vlan {vlan_id}")
            lines.append(f" name {vlan_name}")
        return lines

    async def apply(self, payload: str) -> str:
        commands = [line.strip() for line in payload.splitlines() if line.strip() and line.strip() != "!"]
        if not commands:
            return ""
        try:
            responses = await self.conn.send_configs(
                commands, failed_when_contains=list(AUTHORIZATION_REFUSED), stop_on_failed=True
            )
        except ScrapliPrivilegeError as e:
            raise PrivilegeFailed(f"Login accepted, but configuration mode cannot be reached: {e}") from e
        if responses.failed:
            # Not the command itself: a patch holds secrets, and the error is shown as written.
            sent = len(responses)
            raise PrivilegeFailed(
                f"Login accepted, but the device's command authorization refused command {sent} of {len(commands)}"
                + (f" ({sent - 1} sent before it)" if sent > 1 else "")
            )
        return responses.result

    async def execute(self, request: list[str]) -> list[str]:
        return [r.result for r in await self.conn.send_commands(request, timeout_ops=120)]

    async def send(self, command: str, timeout: float) -> str:
        """One command that may take longer than the usual operation timeout, e.g. a long ping."""
        return (await self.conn.send_command(command, timeout_ops=timeout)).result
