"""
The Cisco Business driver against output in the shape a C1300-48T-4G on 4.1.3.36 prints it, line endings included.
Serial number, hostname and hashes are made up.
"""

import asyncio

import pytest
from acex_devkit.exceptions import AuthenticationFailed, DriverException
from acex_devkit.models.credential import CredentialSecret
from acex_devkit.models.platform import OS, Vendor
from acex_driver_cisco_business_cli.business_cli import CiscoBusinessCLIDriver
from acex_driver_cisco_business_cli.transport import transport as module

M = "<REDACTED>"

INVENTORY = (
    "show inventory\r\r\n\r\r\n"
    'NAME: "1"  DESCR: "Catalyst 1300 Series Managed Switch, 48-port GE, 4x1G SFP (C1300-48T-4G)"  \r\r\n'
    "PID: C1300-48T-4G  VID:  V02  SN: ABC12345678  \r\r\nsw1#"
)

VERSION = (
    "show version\r\n\r"
    "Active-image: flash://system/images/image_4.1.3.36.bin\r\r\n"
    "  Version: 4.1.3.36\r\r\n"
    "  Date: 19-May-2024\r\r\n"
    "Inactive-image: flash://system/images/_image_4.1.3.36.bin\r\r\n"
    "  Version: 4.0.0.1\r\r\nsw1#"
)

CONFIG = """config-file-header
sw1
v4.1.3.36 / RLSB4.1.3_951_191_247
CLI v1.0
file SSD indicator encrypted
@
ssd-control-start
ssd config
ssd file passphrase control unrestricted
no ssd file integrity control
ssd-control-end 00000000000000000000000000000000
!
!
unit-type-control-start
unit-type unit 1 network gi uplink none
unit-type-control-end
!
bonjour interface range vlan 1
hostname sw1
username admin password encrypted $SECRET$HASH privilege 15
!
""".replace("\n", "\r\r\n")


class Switch:
    """The CLI session of a switch: what it prints for each line typed into it."""

    def __init__(self, greeting="\r\n\r\r\n\r\nUser Name:", password="right", prompt="sw1#"):
        self.password, self.prompt, self.typed = password, prompt, []
        self.banner = False
        self.domain = True
        self.logged = ""
        self.mode = ""
        self.output = [greeting.encode()]
        self.stdin = self.stdout = self
        self.closed = False

    def write(self, data):
        line = data.decode().rstrip("\r")
        self.typed.append(line)
        if line == "admin":
            reply = "admin\r\nPassword:"
        elif line == self.password:
            reply = f"********\r\n\r\r\n\r\n{self.prompt}"
        elif line == "terminal datadump":
            reply = f"terminal datadump\r\r\n{self.prompt}"
        elif line == "show inventory":
            reply = INVENTORY
        elif line == "show version":
            reply = VERSION
        elif line == "show running-config":
            reply = "show running-config\r\r\n" + CONFIG + self.prompt
        elif line == "wrong":
            reply = "wrong\r\n\r\n          authentication failed\r\nUser Name:"
        else:
            reply = self.configure(line)
        self.output.append(reply.encode())
        if self.logged:
            # After the prompt, in two pieces, and no prompt again.
            self.output += [self.logged[:30].encode(), self.logged[30:].encode()]
            self.logged = ""

    def configure(self, line):
        """Configuration mode, as far as the tests need it."""
        said = ""
        name = self.prompt.rstrip("#>")
        if self.banner:
            # No prompt until the delimiter, and after it the prompt is printed, erased and printed again.
            if line != "^":
                return f"{line}\r\n\r"
            self.banner = False
            return f"\r\n\r^\r\n{name}{self.mode}#\r\x1b[K{name}{self.mode}#"
        if line == "banner login ^":
            self.banner = True
            return f"{line}\r\n\r"
        if line == "configure terminal":
            self.mode = "(config)"
        elif line == "end":
            self.mode = ""
        elif line == "exit":
            self.mode = "(config)" if self.mode == "(config-if)" else ""
        elif line.startswith("interface "):
            self.mode = "(config-if)"
        elif line == "no channel-group":
            # A tag with a space in it.
            self.logged = "03-Dec-2026 14:51:37 %LINK-W-Not Present:  Po5\r\r\n"
        elif line.startswith("bogus"):
            said = "% Unrecognized command\r\n"
        elif line.startswith("username "):
            said = "Password rejected - Cannot contain the username as part of the password\r\n"
        elif line.startswith("snmp-server community"):
            self.logged = (
                f"03-Dec-2026 13:35:39 %POLICYSNMP-I-COMMUNCR8: SNMP community {line.split()[2]} created\r\r\n"
            )
        elif line.startswith("no ip route "):
            said = "1 entry was deleted\r\n"
        elif line.startswith("ip route ") and "192.0.2.99" in line:
            said = "1 entry was deleted\r\n"
        elif line == "no ip domain name":
            self.domain = False
        elif line.startswith("ip domain name ") and self.domain:
            said = "Domain-name cannot be inserted. Only one Default domain-name can be configured\r\n"
        elif line.startswith("banner motd "):
            said = "% bad parameter value\r\n"
        return f"{line}\r\n{said}{name}{self.mode}#"

    async def read(self, size):
        if not self.output:
            await asyncio.sleep(3600)  # a silent switch
        return self.output.pop(0)

    async def create_process(self, **kwargs):
        return self

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


def session(monkeypatch, switch, password="right"):
    async def connect(*args, **kwargs):
        return switch

    monkeypatch.setattr(module.asyncssh, "connect", connect)
    monkeypatch.setattr(module.CiscoBusinessTransport, "QUIET", 0.01)
    monkeypatch.setattr(module.CiscoBusinessTransport, "BANNER_QUIET", 0.01)
    login = CredentialSecret(id=1, credential_type="userpass", fields={"username": "admin", "password": password})
    return CiscoBusinessCLIDriver().connect("192.0.2.1", [login])


def run(session, call):
    async def go():
        async with session:
            return await call(session)

    return asyncio.run(go())


def test_the_questions_inside_the_session_are_answered(monkeypatch):
    switch = Switch()
    facts = run(session(monkeypatch, switch), lambda s: s.get_facts())

    assert switch.typed[:4] == ["admin", "right", "terminal datadump", "terminal width 0"]
    assert (facts.vendor, facts.os) == (Vendor.cisco, OS.cisco_business)
    assert (facts.hardware_model, facts.os_version, facts.serial_number) == ("C1300-48T-4G", "4.1.3.36", "ABC12345678")
    assert switch.closed


def test_a_switch_that_authenticated_in_ssh_asks_nothing(monkeypatch):
    switch = Switch(greeting="\r\n\r\nsw1#")
    run(session(monkeypatch, switch), lambda s: s.get_facts())

    assert switch.typed[0] == "terminal datadump"


def test_a_wrong_password_is_an_authentication_failure(monkeypatch):
    switch = Switch()
    with pytest.raises(AuthenticationFailed):
        run(session(monkeypatch, switch, password="wrong"), lambda s: s.get_facts())

    assert switch.closed


def test_an_account_without_privileged_access_is_refused(monkeypatch):
    with pytest.raises(DriverException, match="privilege"):
        run(session(monkeypatch, Switch(prompt="sw1>")), lambda s: s.get_facts())


def test_the_configuration_is_read_without_the_echo_and_the_prompt(monkeypatch):
    config = run(session(monkeypatch, Switch()), lambda s: s.get_config())

    assert config.splitlines()[0] == "config-file-header"
    assert "\r" not in config
    assert "sw1#" not in config


def test_the_password_of_a_user_is_masked_and_the_privilege_is_kept():
    driver = CiscoBusinessCLIDriver()
    masked = driver.mask(CONFIG)

    assert "SECRET" not in masked
    assert f"username admin password encrypted {M} privilege 15" in masked.splitlines()
    assert driver.mask(masked) == masked


# The forms a C1300 on 4.1.3.36 writes. Every value is made up: a SECRET that is still there afterwards is a leak.
@pytest.mark.parametrize(
    ("line", "masked"),
    [
        ("enable password level 15 encrypted $15$SECRET", f"enable password level 15 encrypted {M}"),
        ("username viewer password encrypted $15$SECRET", f"username viewer password encrypted {M}"),
        (" password $15$SECRET encrypted", f" password {M} encrypted"),
        ("snmp-server community SECRET ro view Default", f"snmp-server community {M} ro view Default"),
        (
            "snmp-server community SECRET rw 192.0.2.31 view Default",
            f"snmp-server community {M} rw 192.0.2.31 view Default",
        ),
        ('snmp-server community "SECRET ONE SECRET" ro', f"snmp-server community {M} ro"),
        ("snmp-server host 192.0.2.30 traps version 2c SECRET", f"snmp-server host 192.0.2.30 traps version 2c {M}"),
        ("snmp-server host 192.0.2.30 SECRET udp-port 162", f"snmp-server host 192.0.2.30 {M} udp-port 162"),
        (
            "encrypted snmp-server user u3 g3 v3 auth sha SECRET1= priv SECRET2=",
            f"encrypted snmp-server user u3 g3 v3 auth sha {M} priv {M}",
        ),
        ("encrypted snmp-server user u3 g3 v3 auth sha SECRET=", f"encrypted snmp-server user u3 g3 v3 auth sha {M}"),
        ("encrypted radius-server key SECRET=", f"encrypted radius-server key {M}"),
        ("encrypted radius-server host 192.0.2.40 key SECRET=", f"encrypted radius-server host 192.0.2.40 key {M}"),
        ("encrypted tacacs-server key SECRET=", f"encrypted tacacs-server key {M}"),
        ("encrypted tacacs-server host 192.0.2.41 key SECRET=", f"encrypted tacacs-server host 192.0.2.41 key {M}"),
        (
            'radius-server host 192.0.2.40 auth-port 1812 key "SECRET SECRET" priority 1',
            f"radius-server host 192.0.2.40 auth-port 1812 key {M} priority 1",
        ),
        ("sntp authentication-key 1 md5 SECRET", f"sntp authentication-key 1 md5 {M}"),
    ],
)
def test_the_secret_of_a_line_is_masked_and_the_rest_is_kept(line, masked):
    driver = CiscoBusinessCLIDriver()
    once = driver.mask(line + "\n")

    assert once == masked + "\n"
    assert driver.mask(once) == once


@pytest.mark.parametrize(
    "line",
    [
        "ip ssh password-auth",
        "passwords complexity min-length 8",
        "snmp-server group g3 v3 priv",
        "sntp server 192.0.2.10",
    ],
)
def test_a_line_without_a_secret_is_left_alone(line):
    assert CiscoBusinessCLIDriver().mask(line + "\n") == line + "\n"


def test_what_the_switch_says_about_the_file_is_not_configuration():
    normalized = CiscoBusinessCLIDriver().normalize(CONFIG)

    assert "ssd" not in normalized
    assert "unit-type" not in normalized
    assert "config-file-header" not in normalized
    assert "hostname sw1" in normalized.splitlines()


def test_what_is_not_understood_is_reported():
    parsed = CiscoBusinessCLIDriver().parse(CONFIG, None)

    assert parsed.configuration.system.config.hostname.value == "sw1"
    assert [entry.line for entry in parsed.metadata.unmatched] == ["bonjour interface range vlan 1"]


def test_lines_are_applied_in_configuration_mode(monkeypatch):
    switch = Switch()
    payload = "interface gi1\n description uplink\n!\nexit\nhostname sw1\n"
    run(session(monkeypatch, switch), lambda s: s.apply(payload))

    assert switch.typed[4:] == [
        "configure terminal",
        "interface gi1",
        "description uplink",
        "exit",
        "hostname sw1",
        "end",
    ]


@pytest.mark.parametrize(
    ("payload", "message", "typed_last"),
    [
        ("interface gi1\nbogus SECRET\nshutdown\n", "rejected line 2 of 3", "end"),
        ("username SECRET password SECRET\nhostname sw2\n", "rejected line 1 of 2", "end"),
        ("exit\nhostname sw2\n", "Line 1 of 2 left configuration mode", "exit"),
    ],
)
def test_applying_stops_at_the_first_line_that_goes_wrong(monkeypatch, payload, message, typed_last):
    switch = Switch()
    with pytest.raises(DriverException, match=message) as raised:
        run(session(monkeypatch, switch), lambda s: s.apply(payload))

    assert switch.typed[-1] == typed_last
    assert "SECRET" not in str(raised.value)


def test_a_log_message_after_the_prompt_is_not_taken_for_an_answer(monkeypatch):
    switch = Switch()
    payload = "snmp-server community SECRET1 ro\nsnmp-server community SECRET2 rw\nbogus\n"
    with pytest.raises(DriverException, match="rejected line 3 of 3"):
        run(session(monkeypatch, switch), lambda s: s.apply(payload))


def test_a_log_message_whose_tag_has_a_space_does_not_hide_the_prompt(monkeypatch):
    switch = Switch()
    monkeypatch.setattr(module.CiscoBusinessTransport, "COMMAND_TIMEOUT", 0.2)
    run(session(monkeypatch, switch), lambda s: s.apply("interface gi1\n no channel-group\n"))

    assert switch.typed[-2:] == ["no channel-group", "end"]


def test_a_listed_log_message_is_kept_in_the_output():
    listed = "03-Dec-2026 11:55:09 :%LINK-W-Down:  gi1\r\r\n"

    assert module.LOG_MESSAGE.sub("", listed) == listed


def test_a_banner_is_typed_as_one_and_its_lines_are_kept(monkeypatch):
    switch = Switch()
    payload = "banner login ^C\n  Lab switch.\n\n!\n^C\nhostname sw1\n"
    run(session(monkeypatch, switch), lambda s: s.apply(payload))

    assert switch.typed[4:] == [
        "configure terminal",
        "banner login ^",
        "  Lab switch.",
        "",
        "!",
        "^",
        "hostname sw1",
        "end",
    ]


def test_the_text_of_a_refused_banner_is_never_typed(monkeypatch):
    switch = Switch()
    with pytest.raises(DriverException, match="rejected line 1 of 1"):
        run(session(monkeypatch, switch), lambda s: s.apply("banner motd ^\nreload\n^\n"))

    assert "reload" not in switch.typed


@pytest.mark.parametrize("payload", ["banner login ^\na ^ b\nreload\n^\n", "banner login ^\nno end\n"])
def test_a_banner_that_would_end_early_or_never_is_not_typed_at_all(monkeypatch, payload):
    switch = Switch()
    with pytest.raises(DriverException, match="banner"):
        run(session(monkeypatch, switch), lambda s: s.apply(payload))

    assert "configure terminal" not in switch.typed


def test_a_notice_about_a_taken_line_is_not_a_refusal_but_only_after_that_line(monkeypatch):
    switch = Switch()
    run(session(monkeypatch, switch), lambda s: s.apply("no ip route 10.0.0.0 /8 192.0.2.1\n"))
    with pytest.raises(DriverException, match="rejected line 1 of 1"):
        run(session(monkeypatch, Switch()), lambda s: s.apply("ip route 10.0.0.0 /8 192.0.2.99\n"))


def test_the_domain_name_is_cleared_when_the_switch_will_not_overwrite_it(monkeypatch):
    switch = Switch()
    run(session(monkeypatch, switch), lambda s: s.apply("ip domain name lab.example\n"))

    assert switch.typed[4:] == [
        "configure terminal",
        "ip domain name lab.example",
        "no ip domain name",
        "ip domain name lab.example",
        "end",
    ]


def test_a_password_the_user_already_has_is_not_a_refusal():
    reply = "username viewer password SECRET\nPassword cannot repeat current\nsw1(config)#"

    assert not module.CiscoBusinessTransport.answered("username viewer password SECRET", reply)
    other = reply.replace("username viewer password SECRET", "hostname sw2")
    assert module.CiscoBusinessTransport.answered("hostname sw2", other)
