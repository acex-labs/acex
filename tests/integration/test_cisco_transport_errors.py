"""
What the Cisco transports raise when a session cannot be opened.

The collection agent sorts a failed node by the type of the error its driver raises, so a transport that lets a raw
scrapli, asyncssh or socket error through leaves the node without a reason. Only the scrapli connection is replaced
here: the real transports run, one for each Cisco driver.
"""

import asyncio
import re

import pytest
from acex_devkit.exceptions import (
    AuthenticationFailed,
    ConnectionTimeout,
    HostUnreachable,
    PrivilegeFailed,
    SshAlgorithmMismatch,
)
from acex_devkit.models.credential import CredentialSecret
from acex_driver_cisco_ios_cli.transport import transport as classic
from acex_driver_cisco_iosxe_cli.normalizer import CiscoIOSXENormalizer
from acex_driver_cisco_iosxe_cli.transport import transport as iosxe
from asyncssh import KeyExchangeFailed
from scrapli.driver.core.cisco_iosxe.base_driver import PRIVS
from scrapli.exceptions import ScrapliAuthenticationFailed, ScrapliPrivilegeError, ScrapliTimeout

LOGIN = CredentialSecret(id=1, credential_type="userpass", fields={"username": "admin", "password": "pw"})


def auth_failed_by_timeout() -> ScrapliAuthenticationFailed:
    error = ScrapliAuthenticationFailed("timed out opening connection to device")
    error.__cause__ = TimeoutError()
    return error


@pytest.fixture(params=[(iosxe, iosxe.CiscoIOSXETransport), (classic, classic.CiscoIOSTransport)], ids=["iosxe", "ios"])
def transport(request):
    return request.param


def open_failing_with(transport, monkeypatch, error):
    module, transport_class = transport

    class SessionThatFails:
        def __init__(self, **kwargs):
            pass

        async def open(self):
            raise error

    monkeypatch.setattr(module, "AsyncIOSXEDriver", SessionThatFails)
    asyncio.run(transport_class("10.0.0.1", [LOGIN]).open())


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (ScrapliAuthenticationFailed("all authentication methods failed"), AuthenticationFailed),
        (auth_failed_by_timeout(), ConnectionTimeout),
        (ScrapliTimeout("timed out"), ConnectionTimeout),
        (TimeoutError("timed out"), ConnectionTimeout),
        (ScrapliPrivilegeError("Failed to acquire requested privilege level privilege_exec"), PrivilegeFailed),
        (KeyExchangeFailed("No matching key exchange algorithm found"), SshAlgorithmMismatch),
        (KeyExchangeFailed("No matching cipher algorithm found"), SshAlgorithmMismatch),
        (ConnectionRefusedError(61, "Connect call failed"), HostUnreachable),
        (OSError(113, "No route to host"), HostUnreachable),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else value.__name__,
)
def test_an_error_while_opening_is_raised_as_the_devkit_error_for_it(transport, monkeypatch, error, raised):
    with pytest.raises(raised) as caught:
        open_failing_with(transport, monkeypatch, error)

    assert type(caught.value) is raised
    assert caught.value.__cause__ is error


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (ScrapliPrivilegeError("Failed to acquire requested privilege level privilege_exec"), "privilege level"),
        (KeyExchangeFailed("No matching cipher algorithm found"), "cipher algorithm"),
        (ConnectionRefusedError(61, "Connect call failed"), "Connect call failed"),
    ],
    ids=["privilege", "algorithm", "refused"],
)
def test_the_reason_the_device_gave_is_kept_in_the_message(transport, monkeypatch, error, said):
    with pytest.raises(Exception, match=said):
        open_failing_with(transport, monkeypatch, error)


def test_an_error_nobody_expected_is_not_hidden(transport, monkeypatch):
    with pytest.raises(RuntimeError, match="boom"):
        open_failing_with(transport, monkeypatch, RuntimeError("boom"))


def prompt_matches(prompt: str) -> bool:
    levels = iosxe.tolerant_privilege_levels().values()
    return any(re.search(level.pattern, prompt, re.MULTILINE) for level in levels)


@pytest.mark.parametrize(
    "prompt",
    ["router#", "router>", "router(config)#", "switch# ", "switch> ", "switch(config-if)# "],
)
def test_a_prompt_is_recognised_with_and_without_the_space_nxos_prints(prompt):
    assert prompt_matches(prompt)


@pytest.mark.parametrize("line", ["switch#  ", " description uplink # ", "banner motd # "])
def test_a_line_of_a_configuration_is_not_taken_for_a_prompt(line):
    assert not prompt_matches(line)


def test_scrapli_s_own_prompts_are_left_as_they_are():
    iosxe.tolerant_privilege_levels()

    assert PRIVS["privilege_exec"].pattern.endswith("#$")


def test_the_session_is_opened_with_the_tolerant_prompts(monkeypatch):
    given = {}

    class Session:
        def __init__(self, **kwargs):
            given.update(kwargs)

        async def open(self):
            pass

    monkeypatch.setattr(iosxe, "AsyncIOSXEDriver", Session)

    asyncio.run(iosxe.CiscoIOSXETransport("10.0.0.1", [LOGIN]).open())

    assert given["privilege_levels"]["privilege_exec"].pattern.endswith(r"#\s?$")


def test_the_time_nxos_stamps_on_every_reading_is_not_part_of_the_configuration():
    first = "!Command: show running-config\n!Time: Wed Dec  2 10:00:00 2026\nhostname sw\n"
    later = first.replace("10:00:00", "11:00:00")

    assert CiscoIOSXENormalizer().normalize(first).config == CiscoIOSXENormalizer().normalize(later).config
    assert "hostname sw" in CiscoIOSXENormalizer().normalize(first).config
