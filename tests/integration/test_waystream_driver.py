"""
The Waystream iBOS driver against output in the shape an ASR7348-AC on 7.7.21-ED-R prints it. Addresses, serial
number and hashes are made up.
"""

import asyncio
from types import SimpleNamespace

import pytest
from acex.configuration.components.interfaces.interfaces import FrontpanelPort, Svi
from acex.configuration.components.routing.routing import StaticRoute, StaticRouteNextHop
from acex.configuration.components.system.ntp import NtpServer
from acex.configuration.components.system.system import HostName, Location
from acex.configuration.components.vlan.vlan import Vlan
from acex.configuration.configuration import Configuration
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.exceptions import AuthenticationFailed, DriverException
from acex_devkit.models.asset import Asset
from acex_devkit.models.credential import CredentialSecret
from acex_devkit.models.platform import OS, Vendor
from acex_driver_waystream_ibos.ibos_cli import WaystreamIBOSCLIDriver
from acex_driver_waystream_ibos.transport import transport as module

M = "<REDACTED>"
MGMT = "192.0.2.10"

NODE = SimpleNamespace(
    asset=Asset(vendor=Vendor.waystream, serial_number="X", os=OS.waystream_ibos, hardware_model="ASR7348-AC"),
    management_connections=[SimpleNamespace(target_ip=MGMT)],
)

CONFIG = """! version ibos-cma-7.7.21-ED-R (ibos-cma-7.7.21-ED-R.bz2)
interface ethernet0/1
 no shutdown
 port uplink
 exit

interface ethernet1/1
 no shutdown
 vlan member 10
 vlan untagged 10
 exit

interface ethernet1/2
 description "to the core"
 no shutdown
 vlan member 10,20-22
 vlan untagged 20
 exit

interface ethernet1/3
 !volatile interface arp entry 198.51.100.7 0011.2233.4455
 exit

interface ethernet1/48
 ip address 192.0.2.10 255.255.255.248
 no shutdown
 exit

interface downstream0
 no shutdown
 exit

logging console debugging

ntp server 192.0.2.123

ip route 0.0.0.0/0 192.0.2.9

ip route 198.51.100.0/24 192.0.2.9

clock timezone CET

username admin password $1$madeup$HASH encrypted
!end
""".replace("\n", "\r\n")

driver = WaystreamIBOSCLIDriver()


def parse(config: str = CONFIG):
    return driver.parse(driver.mask(driver.normalize(config)), NODE)


def values(component, *names):
    return {n: getattr(component, n).value for n in names if getattr(component, n, None) is not None}


SWITCHPORT = ("switchport_mode", "access_vlan", "trunk_allowed_vlans", "native_vlan")


def test_ports_are_placed_on_the_hardware():
    interfaces = parse().configuration.interfaces

    assert values(interfaces["ethernet1/1"], "module_index", "index", "enabled") == {
        "module_index": 0,
        "index": 0,
        "enabled": True,
    }
    assert values(interfaces["ethernet0/1"], "module_index", "index") == {"module_index": 1, "index": 0}
    assert values(interfaces["ethernet1/3"], "enabled") == {"enabled": False}


def test_vlan_membership_is_read_as_access_or_trunk():
    config = parse().configuration

    assert values(config.interfaces["ethernet1/1"], *SWITCHPORT) == {"switchport_mode": "access", "access_vlan": 10}
    assert values(config.interfaces["ethernet1/2"], *SWITCHPORT) == {
        "switchport_mode": "trunk",
        "trunk_allowed_vlans": [10, 20, 21, 22],
        "native_vlan": 20,
    }
    assert sorted(config.network_instances["global"].vlans) == ["10", "20", "21", "22"]


def test_what_is_not_modelled_is_unmatched_in_the_switch_s_own_words():
    unmatched = [u.line for u in parse().metadata.unmatched]

    assert unmatched == [" port uplink", "interface downstream0", " no shutdown", "logging console debugging"]


def test_secrets_are_masked_once():
    config = (
        "username admin password $1$x$y encrypted\n"
        "enable secret hunter2\n"
        "snmp-group version 2c\n community private read-write view all\n"
        "radius server 192.0.2.1 secret hunter2\n"
    )

    masked = driver.mask(config)

    assert "hunter2" not in masked and "private" not in masked and "$1$x$y" not in masked
    assert f"username admin password {M} encrypted" in masked
    assert driver.mask(masked) == masked


def test_a_parsed_configuration_renders_and_reads_back_the_same():
    first = parse().configuration

    again = driver.parse(driver.render(first, NODE).payload, NODE)

    assert again.metadata.unmatched == []
    assert ConfigDiffer().diff(desired_config=again.configuration, observed_config=first).is_empty()


def declared(*components):
    configuration = Configuration("lab")
    for component in components:
        configuration.add(component)
    return configuration.as_model()


def patch(*components, prune=False, observed=CONFIG):
    diff = ConfigDiffer().diff(desired_config=declared(*components), observed_config=parse(observed).configuration)
    return driver.render_patch(diff.scoped([], prune), NODE)


def lines(result):
    return result.payload.split("\n") if result.payload else []


def port(index, **kwargs):
    return FrontpanelPort(name=f"p{index}", index=index, module_index=0, **kwargs)


def test_an_access_port_that_moves_leaves_its_old_vlan():
    result = patch(port(0, switchport_mode="access", access_vlan=30))

    assert lines(result) == [
        "interface ethernet1/1",
        " no vlan untagged 10",
        " no vlan member 10",
        " vlan member 30",
        " vlan untagged 30",
        " exit",
    ]


def test_a_trunk_gains_and_loses_only_what_differs():
    result = patch(port(1, switchport_mode="trunk", trunk_allowed_vlans=[10, 20, 30], native_vlan=20))

    assert lines(result) == ["interface ethernet1/2", " no vlan member 21-22", " vlan member 30", " exit"]


def test_a_description_alone_leaves_the_vlans_alone():
    result = patch(port(0, description="printer room"))

    assert lines(result) == ["interface ethernet1/1", ' description "printer room"', " exit"]


def test_a_port_declared_without_a_module_is_still_the_switch_s_port():
    result = patch(FrontpanelPort(name="p", index=0, switchport_mode="access", access_vlan=30, enabled=True))

    assert " no vlan member 10" in lines(result)
    assert " no shutdown" not in lines(result)


def test_new_components_are_written_whole():
    route = StaticRoute(name="r", prefix="203.0.113.0/24")
    result = patch(
        HostName(name="h", value="sw1"),
        Location(name="l", value="rack 1"),
        NtpServer(name="n", address="192.0.2.124"),
        route,
        StaticRouteNextHop(name="nh", static_route=route, next_hop="192.0.2.9"),
    )

    assert lines(result) == [
        "hostname sw1",
        'snmp mib system location "rack 1"',
        "ntp server 192.0.2.124",
        "ip route 203.0.113.0/24 192.0.2.9",
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": False},
        {"switchport_mode": "access", "access_vlan": 10},
    ],
)
def test_the_port_acex_comes_in_through_is_not_cut(change):
    result = patch(port(47, **change))

    assert result.payload == ""
    assert ["interfaces", "p47"] in result.metadata.unrendered


def test_pruning_removes_what_is_known_to_be_removable_and_never_the_default_route():
    result = patch(port(0, enabled=True), prune=True)

    assert lines(result) == ["no clock timezone", "no ntp server 192.0.2.123", "no ip route 198.51.100.0/24 192.0.2.9"]
    assert ["system", "aaa", "authentication", "users", "admin"] in result.metadata.unrendered


class Switch:
    """The CLI session of a switch: what it prints for each line typed into it."""

    def __init__(self, replies=None, secret=None, config=CONFIG):
        self.replies, self.secret, self.config = replies or {}, secret, config
        self.mode, self.typed, self.asked = ">", [], False
        self.out = asyncio.Queue()
        self.say("\r\niBOS 7.7.21-ED-R Copyright\r\nibos> ")

    def say(self, text):
        self.out.put_nowait(text.encode())

    def prompt(self):
        return f"ibos{self.mode} "

    def write(self, data):
        line = data.decode().rstrip("\r")
        self.typed.append(line)
        if self.asked:
            self.asked = False
            self.mode = "#" if line == self.secret else ">"
            return self.say(f"\r\n{self.prompt()}")
        said = self.replies.get(line, "")
        if line == "enable":
            if self.secret:
                self.asked = True
                return self.say(f"{line}\r\nPassword: ")
            self.mode = "#"
        elif line == "configure terminal":
            self.mode = "(config)#"
        elif line.startswith("interface "):
            self.mode = "(config-if-eth)#"
        elif line == "exit":
            self.mode = "(config)#"
        elif line == "end":
            self.mode = "#"
        elif line == "show running-config":
            said = self.config
        self.say(f"{line}\r\n{said}{self.prompt()}")

    async def read(self, size):
        return await self.out.get()


def connect(monkeypatch, switch, *extra):
    class Connection:
        async def create_process(self, **kwargs):
            return SimpleNamespace(stdin=switch, stdout=switch)

        def close(self):
            pass

        async def wait_closed(self):
            pass

    async def fake(*args, **kwargs):
        return Connection()

    monkeypatch.setattr(module.asyncssh, "connect", fake)
    login = CredentialSecret(id=1, credential_type="userpass", fields={"username": "admin", "password": "x"})
    return driver.connect(MGMT, [login, *extra])


@pytest.mark.asyncio
async def test_the_login_goes_to_admin_mode_and_reads_the_whole_configuration(monkeypatch):
    switch = Switch()

    async with connect(monkeypatch, switch) as session:
        config = await session.get_config()

    assert switch.typed == ["enable", "terminal width 65535", "terminal no pager", "show running-config"]
    assert config.startswith("! version") and config.rstrip().endswith("!end")


@pytest.mark.asyncio
async def test_an_enable_secret_comes_from_the_privilege_escalation_credential(monkeypatch):
    switch = Switch(secret="s3cret")
    secret = CredentialSecret(id=2, credential_type="privilege_escalation", fields={"password": "s3cret"})

    async with connect(monkeypatch, switch, secret):
        pass

    assert switch.typed[:2] == ["enable", "s3cret"]


@pytest.mark.asyncio
async def test_an_enable_secret_nobody_gave_fails_the_login(monkeypatch):
    with pytest.raises(AuthenticationFailed):
        async with connect(monkeypatch, Switch(secret="s3cret")):
            pass


@pytest.mark.asyncio
async def test_a_configuration_cut_short_is_refused(monkeypatch):
    switch = Switch(config="! version x\r\ninterface ethernet1/1\r\n")

    async with connect(monkeypatch, switch) as session:
        with pytest.raises(DriverException, match="not whole"):
            await session.get_config()


@pytest.mark.asyncio
async def test_apply_stops_at_the_first_line_the_switch_answers(monkeypatch):
    switch = Switch(replies={"bad line": "%-ERR: bad line\r\n       ^^^ Invalid command\r\n"})

    async with connect(monkeypatch, switch) as session:
        with pytest.raises(DriverException, match="rejected line 2 of 3"):
            await session.apply("interface ethernet1/1\n bad line\n exit")

    assert switch.typed[-3:] == ["interface ethernet1/1", "bad line", "end"]
    assert "write" not in " ".join(switch.typed)


@pytest.mark.asyncio
async def test_an_exit_at_the_configuration_root_is_not_typed(monkeypatch):
    switch = Switch()

    async with connect(monkeypatch, switch) as session:
        await session.apply("hostname sw1\n exit\nntp server 192.0.2.1")

    assert switch.typed[3:] == ["configure terminal", "hostname sw1", "ntp server 192.0.2.1", "end"]


@pytest.mark.asyncio
async def test_facts(monkeypatch):
    version = (
        "Intelligent Broadband Operating System (iBOS), Version 7.7.21-ED-R\r\n"
        "System: ASR7348-AC, 4 10/25GE SFP+, 48 2.5GBASE-T ports, L3 Switch, AC\r\n"
        "Serial number/Base MAC address: ABC00000000000000/001122334455\r\n"
    )
    switch = Switch(replies={"show version": version})

    async with connect(monkeypatch, switch) as session:
        facts = await session.get_facts()

    assert (facts.os_version, facts.hardware_model, facts.serial_number) == (
        "7.7.21-ED-R",
        "ASR7348-AC",
        "ABC00000000000000",
    )


TWO_ADDRESSES = CONFIG.replace(
    "interface downstream0",
    "interface vlan30\r\n ip address 198.51.100.1 255.255.255.128\r\n ip address 198.51.100.2 255.255.255.128\r\n"
    " no shutdown\r\n exit\r\n\r\ninterface downstream0",
)


def test_the_first_address_is_the_interface_s_and_the_others_are_unmatched():
    result = parse(TWO_ADDRESSES)

    assert result.configuration.interfaces["vlan30"].ipv4.value == "198.51.100.1/25"
    assert " ip address 198.51.100.2 255.255.255.128" in [u.line for u in result.metadata.unmatched]


def vlan_interface(**kwargs):
    vlan = Vlan(name="v30", vlan_id=30)
    return Svi(name="svi30", index=0, vlan=vlan, **kwargs)


def test_a_new_address_is_added_before_the_old_one_is_removed():
    result = patch(vlan_interface(ipv4="198.51.100.9/25"), observed=TWO_ADDRESSES)

    assert lines(result) == [
        "interface vlan30",
        " ip address 198.51.100.9 255.255.255.128",
        " no ip address 198.51.100.1 255.255.255.128",
        " exit",
    ]


def test_pruning_removes_a_vlan_interface():
    result = patch(HostName(name="h", value="sw1"), prune=True, observed=TWO_ADDRESSES)

    assert "no interface vlan30" in lines(result)


def test_a_route_the_switch_already_has_is_not_sent_again():
    route = StaticRoute(name="default", prefix="0.0.0.0/0")

    result = patch(route, StaticRouteNextHop(name="nh", static_route=route, next_hop="192.0.2.9"))

    assert result.payload == ""
    assert result.metadata.unrendered == []
