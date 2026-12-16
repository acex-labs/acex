"""What the transport raises when the device lets the account log in but not change the configuration."""

import asyncio

import pytest
from acex_devkit.exceptions import PrivilegeFailed
from acex_driver_cisco_iosxe_cli.transport.transport import CiscoIOSXETransport
from scrapli.exceptions import ScrapliPrivilegeError
from scrapli.response import MultiResponse, Response

REFUSED = "Command authorization failed."


class _Refused:
    async def send_configs(self, commands, **options):
        raise ScrapliPrivilegeError("could not acquire configuration mode")


class _Device:
    """Answers each command as told, and marks an answer failed as scrapli does for the markers it is given."""

    def __init__(self, replies=None):
        self.replies = replies or {}
        self.sent = []

    async def send_configs(self, commands, failed_when_contains=None, stop_on_failed=False):
        responses = MultiResponse()
        for command in commands:
            self.sent.append(command)
            response = Response("10.0.0.1", command, failed_when_contains=failed_when_contains)
            response.record_response(self.replies.get(command, "").encode())
            responses.append(response)
            if stop_on_failed and response.failed:
                break
        return responses


class _Reads:
    """Answers each show command as told, and an empty line to the others."""

    def __init__(self, outputs):
        self.outputs = outputs

    async def send_command(self, command, timeout_ops=None):
        response = Response("10.0.0.1", command)
        response.record_response(self.outputs.get(command, "").encode())
        return response


def get_config(conn):
    transport = CiscoIOSXETransport("10.0.0.1", [])
    transport.conn = conn
    return asyncio.run(transport.get_config())


def apply(conn, payload):
    transport = CiscoIOSXETransport("10.0.0.1", [])
    transport.conn = conn
    return asyncio.run(transport.apply(payload))


def test_an_account_that_cannot_enter_configuration_mode_is_a_privilege_failure():
    with pytest.raises(PrivilegeFailed, match="configuration mode"):
        apply(_Refused(), "hostname sw-a")


def test_a_payload_that_is_taken_is_applied():
    device = _Device()

    apply(device, "hostname sw-a\n!\nntp server 10.0.0.9")

    assert device.sent == ["hostname sw-a", "ntp server 10.0.0.9"]


def test_a_command_the_authorization_refuses_is_a_privilege_failure_and_stops_the_push():
    device = _Device({"snmp-server community s3cret RO": REFUSED})

    with pytest.raises(PrivilegeFailed, match=r"refused command 2 of 3 \(1 sent before it\)") as refused:
        apply(device, "hostname sw-a\nsnmp-server community s3cret RO\nntp server 10.0.0.9")

    assert device.sent == ["hostname sw-a", "snmp-server community s3cret RO"]
    assert "s3cret" not in str(refused.value)


def test_a_refusal_of_the_first_command_says_nothing_was_sent_before_it():
    device = _Device({"hostname sw-a": "% Authorization failed."})

    with pytest.raises(PrivilegeFailed) as refused:
        apply(device, "hostname sw-a\nntp server 10.0.0.9")

    assert str(refused.value).endswith("refused command 1 of 2")


def test_a_command_the_device_does_not_understand_is_not_an_authorization_failure():
    device = _Device({"bogus": "% Invalid input detected at '^' marker."})

    apply(device, "bogus\nhostname sw-a")

    assert device.sent == ["bogus", "hostname sw-a"]


@pytest.mark.parametrize("refusal", [REFUSED, "% Authorization failed.", f"\n{REFUSED}\n\n"])
def test_a_running_config_the_authorization_refuses_is_a_privilege_failure_and_not_the_config(refusal):
    with pytest.raises(PrivilegeFailed, match="refused 'show running-config'"):
        get_config(_Reads({"show running-config": refusal}))


def test_a_running_config_is_returned_as_it_is_read():
    config = "Building configuration...\nhostname sw-a\nend"

    assert get_config(_Reads({"show running-config": config})) == config


def test_a_running_config_that_mentions_the_refusal_in_its_text_is_still_a_config():
    config = f"Building configuration...\nbanner motd ^{REFUSED}^\nend"

    assert get_config(_Reads({"show running-config": config})) == config
