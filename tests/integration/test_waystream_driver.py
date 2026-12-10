"""
The Waystream iBOS driver against output in the shape an ASR7348-AC on 7.7.21-ED-R prints it. Addresses, serial
number and hashes are made up.
"""

import asyncio
from types import SimpleNamespace

import pytest
from acex.configuration.components.acl.acl import Ipv4Acl, Ipv4AclEntry
from acex.configuration.components.interfaces.interfaces import FrontpanelPort, LagInterface, Svi
from acex.configuration.components.routing.routing import StaticRoute, StaticRouteNextHop
from acex.configuration.components.spanning_tree.spanning_tree import SpanningTreeMSTP, SpanningTreeMstpInstance
from acex.configuration.components.system.ntp import NtpServer
from acex.configuration.components.system.snmp import SnmpCommunity, SnmpServer
from acex.configuration.components.system.system import HostName, Location
from acex.configuration.components.vlan.vlan import Vlan
from acex.configuration.configuration import Configuration
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.exceptions import AuthenticationFailed, DriverException
from acex_devkit.exceptions import ConnectionError as DeviceConnectionError
from acex_devkit.models.acl_model import AddressWildcard
from acex_devkit.models.asset import Asset
from acex_devkit.models.credential import CredentialSecret
from acex_devkit.models.platform import OS, Vendor
from acex_driver_waystream_ibos_cli.driver import WaystreamIBOSCLIDriver
from acex_driver_waystream_ibos_cli.transport import transport as module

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
        said = await self.out.get()
        if isinstance(said, Exception):
            raise said
        return said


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
@pytest.mark.parametrize("lost", [module.asyncssh.ConnectionLost("Connection lost"), b""])
async def test_a_connection_lost_while_reading_is_a_connection_error(monkeypatch, lost):
    switch = Switch()

    async with connect(monkeypatch, switch) as session:
        switch.write = lambda data: switch.out.put_nowait(lost)
        with pytest.raises(DeviceConnectionError):
            await session.get_config()


@pytest.mark.asyncio
async def test_a_line_that_cannot_be_sent_is_a_connection_error(monkeypatch):
    def closed(data):
        raise BrokenPipeError("Channel not open for sending")

    switch = Switch()

    async with connect(monkeypatch, switch) as session:
        switch.write = closed
        with pytest.raises(DeviceConnectionError):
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


@pytest.mark.asyncio
async def test_a_lone_serial_number_without_a_mac_address_is_read(monkeypatch):
    switch = Switch(replies={"show version": "Serial number/Base MAC address: 001122334455\r\n"})

    async with connect(monkeypatch, switch) as session:
        facts = await session.get_facts()

    assert facts.serial_number == "001122334455"


@pytest.mark.asyncio
async def test_an_error_answer_is_not_facts(monkeypatch):
    error = "%-ERR: show version\r\n       ^^^^^^^ Invalid command\r\n"
    switch = Switch(replies={"show version": error})

    async with connect(monkeypatch, switch) as session:
        with pytest.raises(DriverException):
            await session.get_facts()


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


FEATURE_PORTS = """interface ethernet1/9
 spanning-tree enable
 spanning-tree instance default priority 64 path-cost 20000
 spanning-tree edgeport
 spanning-tree edgeport bpdu-guard enable
 exit

interface ethernet1/10
 port aggregator join aggregator1
 exit

interface aggregator1
 vlan member 10,20
 vlan untagged 10
 no shutdown
 exit

interface downstream0"""

FEATURE_GLOBALS = """snmp-group version 2c
 notify 192.0.2.30 community watch trap
 notify 192.0.2.31 community watch trap udp-port 1162
 community watch read-only view acex-all
 community change read-write view acex-all
 exit

snmp view acex-all include .1

access-list mgmt
 description who may in
 seq 10 permit tcp any host 192.0.2.1 22
 seq 20 permit udp 198.51.100.0/24 any range 1000 2000 log
 seq 30 deny icmp 198.51.100.0/24 any echo
 seq 40 permit ip any any protocol 89
 exit

spanning-tree mst
 instance 1 vlan 10-12,20
 instance 1 priority 8192
 region lab
 revision 3
 exit

logging console debugging"""

FEATURES = CONFIG.replace("\r\n", "\n").replace("interface downstream0", FEATURE_PORTS)
FEATURES = FEATURES.replace("logging console debugging", FEATURE_GLOBALS)


def community(name):
    return SnmpCommunity(name=name, community=name)


def receiver(address, **kwargs):
    return SnmpServer(name=address, address=address, version="v2c", community="watch", **kwargs)


def access_list(*entries):
    acl = Ipv4Acl(name="mgmt")
    return [acl, *(Ipv4AclEntry(name=f"e{e['sequence_id']}", ipv4_acl=acl, **e) for e in entries)]


SSH_ENTRY = {
    "sequence_id": 10,
    "action": "permit",
    "protocol": "tcp",
    "source_address": "any",
    "destination_address": "192.0.2.1/32",
    "destination_port": "22",
}


def mst(**kwargs):
    return SpanningTreeMstpInstance(name="one", instance_id=1, **kwargs)


def test_snmp_acls_aggregation_and_spanning_tree_are_read():
    result = parse(FEATURES)
    config = result.configuration

    assert sorted(config.system.snmp.trap_servers) == ["192.0.2.30", "192.0.2.31"]
    assert config.system.snmp.trap_servers["192.0.2.31"].port.value == 1162
    assert len(config.system.snmp.communities) == 1
    entries = config.acl.ipv4_acls["mgmt"].acl_entries
    assert sorted(entries) == ["10", "20", "40"]
    assert entries["20"].destination_port.value == "1000-2000"
    assert entries["40"].protocol.value == "ospf"
    assert config.stp.mstp.mst_instances["1"].vlan.value == [10, 11, 12, 20]
    assert config.stp.mstp.config.revision.value == 3
    interfaces = config.interfaces
    assert values(interfaces["ethernet1/9"], "stp_portfast", "stp_bpdu_guard", "stp_cost", "stp_port_priority") == {
        "stp_portfast": True,
        "stp_bpdu_guard": True,
        "stp_cost": 20000,
        "stp_port_priority": 64,
    }
    assert values(interfaces["ethernet1/10"], "aggregate_id", "lacp_mode") == {
        "aggregate_id": 1,
        "lacp_mode": "active",
    }
    assert values(interfaces["aggregator1"], "aggregate_id", *SWITCHPORT) == {
        "aggregate_id": 1,
        "switchport_mode": "trunk",
        "trunk_allowed_vlans": [10, 20],
        "native_vlan": 10,
    }
    unmatched = [u.line for u in result.metadata.unmatched]
    for line in (
        " community <REDACTED> read-write view acex-all",
        " description who may in",
        " seq 30 deny icmp 198.51.100.0/24 any echo",
        " region lab",
        " spanning-tree enable",
    ):
        assert line in unmatched


def test_declared_features_read_back_as_declared():
    wanted = declared(
        community("watch"),
        receiver("192.0.2.30"),
        receiver("192.0.2.31", port=1162),
        *access_list(SSH_ENTRY),
        SpanningTreeMSTP(
            name="mst",
            revision=3,
            max_hop=25,
            bridge_priority=8192,
            hello_time=3,
            forward_delay=20,
            max_age=25,
            hold_count=5,
        ),
        SpanningTreeMstpInstance(name="1", instance_id=1, vlan=[10, 11, 12], bridge_priority=8192),
        LagInterface(
            name="lag1",
            index=0,
            aggregate_id=1,
            enabled=True,
            switchport_mode="trunk",
            trunk_allowed_vlans=[10],
            native_vlan=10,
        ),
        port(8, stp_portfast=True, stp_bpdu_guard=True, stp_cost=20000, stp_port_priority=64),
        port(9, aggregate_id=1, lacp_mode="active"),
    )

    read_back = driver.parse(driver.render(wanted, NODE).payload, NODE)

    diff = ConfigDiffer().diff(desired_config=wanted, observed_config=read_back.configuration)
    # A network instance's list of interfaces has no line of its own.
    assert [c.path for c in diff.added + diff.changed if c.path[0] != "network_instances"] == []
    assert read_back.metadata.unmatched == []


def test_snmp_lines_are_written_in_their_group_with_a_view():
    result = patch(community("public1"), receiver("192.0.2.30"))

    assert lines(result) == [
        "snmp view acex-all include .1",
        "snmp-group version 2c",
        " community public1 read-only view acex-all",
        " notify 192.0.2.30 community watch trap",
        " exit",
    ]


def test_an_access_list_entry_is_replaced_in_place_and_the_extra_ones_are_pruned():
    result = patch(*access_list({**SSH_ENTRY, "destination_port": "443"}), prune=True, observed=FEATURES)

    written = lines(result)
    assert " seq 10 permit tcp any host 192.0.2.1 443" in written
    assert " no seq 20" in written and " no seq 40" in written
    assert " no seq 10" not in written
    assert written[written.index(" no seq 20") - 1] == "access-list mgmt"
    assert "no access-list mgmt" not in written


def test_an_access_list_entry_the_switch_cannot_write_stops_the_write():
    entry = {**SSH_ENTRY, "source_address": AddressWildcard(address="10.0.1.1", wildcard="0.0.255.0")}

    with pytest.raises(DriverException, match="10.0.1.1 0.0.255.0"):
        patch(*access_list(entry), prune=True, observed=FEATURES)


def test_an_access_list_nobody_declares_is_left_alone():
    result = patch(HostName(name="h", value="sw1"), prune=True, observed=FEATURES)

    assert "seq" not in result.payload and "access-list" not in result.payload
    assert ["acl", "ipv4_acls", "mgmt"] in result.metadata.unrendered


def test_pruned_snmp_goes_by_address_and_a_masked_community_is_never_typed():
    result = patch(HostName(name="h", value="sw1"), prune=True, observed=FEATURES)

    written = lines(result)
    assert " no notify 192.0.2.30" in written and " no notify 192.0.2.31" in written
    assert "<REDACTED>" not in result.payload


def test_an_mst_instance_loses_the_vlans_it_no_longer_has():
    result = patch(mst(vlan=[10, 11, 12, 30]), observed=FEATURES)

    assert lines(result) == ["spanning-tree mst", " no instance 1 vlan 20", " instance 1 vlan 10-12,30", " exit"]


def test_taking_bpdu_guard_away_keeps_the_edge_port():
    result = patch(port(8, stp_bpdu_guard=False), observed=FEATURES)

    assert lines(result) == [
        "interface ethernet1/9",
        " no spanning-tree edgeport bpdu-guard enable",
        " spanning-tree edgeport",
        " exit",
    ]


def test_a_port_leaves_its_vlans_before_it_joins_an_aggregator():
    result = patch(port(0, aggregate_id=2))

    assert lines(result) == [
        "interface ethernet1/1",
        " no vlan untagged 10",
        " no vlan member 10",
        " port aggregator join aggregator2",
        " exit",
    ]


def test_the_management_port_joins_no_aggregator():
    result = patch(port(47, aggregate_id=2))

    assert result.payload == ""
    assert ["interfaces", "p47"] in result.metadata.unrendered


def test_an_aggregator_with_member_ports_is_not_removed():
    result = patch(HostName(name="h", value="sw1"), prune=True, observed=FEATURES)

    assert "no interface aggregator1" not in lines(result)
    assert ["interfaces", "aggregator1"] in result.metadata.unrendered


def test_a_changed_acl_entry_is_closed_with_its_list():
    result = patch(*access_list({**SSH_ENTRY, "destination_port": "443"}), observed=FEATURES)

    assert lines(result) == ["access-list mgmt", " seq 10 permit tcp any host 192.0.2.1 443", " exit"]


def test_speed_and_duplex_share_a_line():
    observed = CONFIG.replace("interface ethernet1/1\r\n", "interface ethernet1/1\r\n media 100-full\r\n")

    assert values(parse(observed).configuration.interfaces["ethernet1/1"], "speed", "duplex") == {
        "speed": 100000,
        "duplex": "full",
    }
    assert lines(patch(port(0, duplex="half", speed=100000), observed=observed)) == [
        "interface ethernet1/1",
        " media 100-half",
        " exit",
    ]
    assert lines(patch(port(0, speed=1000000))) == ["interface ethernet1/1", " media 1000-full", " exit"]


def test_the_management_port_keeps_its_speed():
    result = patch(port(47, speed=100000))

    assert result.payload == ""
    assert ["interfaces", "p47"] in result.metadata.unrendered
