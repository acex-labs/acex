"""
What the Cisco Business driver reads and writes. The configuration is in the shape a C1300-48T-4G on 4.1.3.36
writes it; every name, address, secret and hash is made up.
"""

from types import SimpleNamespace

import pytest
from acex.configuration.components.acl.acl import Ipv4Acl, Ipv4AclEntry
from acex.configuration.components.interfaces.interfaces import FrontpanelPort, LagInterface, Svi
from acex.configuration.components.routing.routing import StaticRoute, StaticRouteNextHop
from acex.configuration.components.system.aaa import LocalUser
from acex.configuration.components.system.dhcp import DHCPSnooping
from acex.configuration.components.system.snmp import SnmpCommunity
from acex.configuration.components.system.system import DomainName, HostName, LoginBanner
from acex.configuration.components.vlan.vlan import Vlan
from acex.configuration.configuration import Configuration
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.models.asset import Asset
from acex_devkit.models.composed_configuration import ReferenceTo
from acex_devkit.models.platform import OS, Vendor
from acex_driver_cisco_business_cli.business_cli import CiscoBusinessCLIDriver

DRIVER = CiscoBusinessCLIDriver()

RUNNING = """spanning-tree priority 8192
vlan database
vlan 10,20,30
exit
bonjour interface range vlan 1
ip access-list extended mgmt
permit tcp 10.0.0.0 0.0.0.255 any 10.1.1.1 0.0.0.0 www ace-priority 10
permit udp any 1000-2000 any domain ace-priority 20 log-input
deny icmp any any any any ace-priority 30
deny ip any any ace-priority 40
exit
hostname sw1
logging host 192.0.2.20
username admin password encrypted FAKEHASH privilege 15
ip ssh server
snmp-server location "lab bench"
snmp-server community fakecommunity ro view Default
snmp-server host 192.0.2.30 traps version 2c fakecommunity
snmp-server host 192.0.2.32 traps version 3 priv monitor
clock timezone CET +1
sntp server 192.0.2.10
ip domain name lab.example
ip name-server  192.0.2.53
!
interface vlan 10
 name users
 ip address 10.99.10.1 255.255.255.0
!
interface vlan 20
 name "with space"
!
interface GigabitEthernet2
 description "access port"
 spanning-tree portfast
 switchport access vlan 10
!
interface GigabitEthernet3
 shutdown
 spanning-tree bpduguard enable
 switchport mode trunk
 switchport trunk native vlan 30
 switchport trunk allowed vlan 10,20,30
 ip dhcp snooping trust
!
interface GigabitEthernet48
 speed 100
 channel-group 1 mode auto
!
interface Port-Channel1
 switchport mode trunk
 switchport trunk allowed vlan 10,20
!
exit
banner login ^C
Lab switch.
exit
^C
ip dhcp snooping
ip dhcp snooping vlan 10
ip dhcp snooping vlan 20
ip default-gateway 192.0.2.1
ip route 10.50.0.0 /16 192.0.2.1
ip route 10.60.0.0 /16 192.0.2.1 metric 5
"""


def node(model: str = "C1300-48T-4G"):
    asset = Asset(vendor=Vendor.cisco, serial_number="ABC0001", os=OS.cisco_business, hardware_model=model)
    return SimpleNamespace(asset=asset)


def values(component, *names):
    return tuple(None if (value := getattr(component, name)) is None else value.value for name in names)


@pytest.fixture
def parsed():
    return DRIVER.parse(RUNNING, node())


def test_vlans_and_their_names_are_one_component_each(parsed):
    vlans = parsed.configuration.network_instances["global"].vlans

    assert {key: values(vlan, "vlan_name")[0] for key, vlan in vlans.items()} == {
        "10": "users",
        "20": "with space",
        "30": None,
    }


def test_a_section_holding_only_a_vlan_name_is_no_interface(parsed):
    assert "vlan 10" in parsed.configuration.interfaces
    assert "vlan 20" not in parsed.configuration.interfaces


def test_ports_are_placed_on_the_hardware(parsed):
    interfaces = parsed.configuration.interfaces
    access, trunk = interfaces["GigabitEthernet2"], interfaces["GigabitEthernet3"]

    assert values(access, "index", "module_index", "switchport_mode", "access_vlan", "enabled") == (
        1,
        0,
        "access",
        10,
        True,
    )
    assert values(access, "description", "stp_portfast") == ("access port", True)
    assert values(trunk, "switchport_mode", "native_vlan", "trunk_allowed_vlans", "enabled", "stp_bpdu_guard") == (
        "trunk",
        30,
        [10, 20, 30],
        False,
        True,
    )
    assert values(interfaces["GigabitEthernet48"], "index", "speed", "aggregate_id", "lacp_mode") == (
        47,
        100000,
        1,
        "active",
    )
    assert values(interfaces["Port-Channel1"], "aggregate_id", "trunk_allowed_vlans") == (1, [10, 20])
    assert list(parsed.configuration.system.dhcp.snooping.trust_interfaces) == ["GigabitEthernet3"]


def test_acl_entries_are_read_with_ports_as_numbers(parsed):
    entries = parsed.configuration.acl.ipv4_acls["mgmt"].acl_entries

    assert values(entries["10"], "action", "protocol", "source_port", "destination_port") == (
        "permit",
        "tcp",
        None,
        "80",
    )
    assert str(entries["10"].destination_address.value) == "10.1.1.1/32"
    assert values(entries["20"], "source_port", "destination_port", "log") == ("1000-2000", "53", True)
    assert [values(entries[key], "protocol")[0] for key in ("30", "40")] == ["icmp", "ip"]


def test_system_settings_and_routes_are_read(parsed):
    system = parsed.configuration.system
    routes = parsed.configuration.network_instances["global"].protocols.static_routes

    assert values(system.config, "hostname", "domain_name", "location", "default_gateway") == (
        "sw1",
        "lab.example",
        "lab bench",
        "192.0.2.1",
    )
    assert values(system.config, "login_banner") == ("Lab switch.\nexit",)
    assert values(system.clock.config, "timezone") == ("CET 1",)
    assert system.dhcp.snooping.vlans.value == [10, 20]
    assert list(system.dns.dns_servers) == ["192.0.2.53"]
    assert list(system.ntp.servers) == ["192.0.2.10"]
    assert values(system.snmp.trap_servers["192.0.2.32"], "version", "username") == ("v3", "monitor")
    assert values(system.aaa.authentication.users["admin"], "privilege", "password_hashed") == (15, "FAKEHASH")
    assert values(routes["10.60.0.0/16"].next_hops["192.0.2.1"], "metric") == (5,)
    assert parsed.configuration.stp.rstp.config.bridge_priority.value == 8192


def test_spans_and_unmatched_lines_are_those_of_the_stored_text(parsed):
    lines = DRIVER.normalize(RUNNING).splitlines()

    def spanned(*path):
        return [lines[n - 1] for s in parsed.metadata.spans if s.path == list(path) for n in range(s.start, s.end + 1)]

    assert [entry.line for entry in parsed.metadata.unmatched] == ["bonjour interface range vlan 1"]
    assert spanned("interfaces", "GigabitEthernet2")[:2] == [
        "interface GigabitEthernet2",
        ' description "access port"',
    ]
    assert ' name "with space"' in spanned("network_instances", "global", "vlans", "20")


def test_what_is_read_is_written_back_and_read_the_same(parsed):
    rendered = DRIVER.render(parsed.configuration, node()).payload
    again = DRIVER.parse(rendered, node())

    assert again.metadata.unmatched == []
    assert again.configuration.model_dump(mode="json") == parsed.configuration.model_dump(mode="json")


def composed(*components):
    configuration = Configuration("lab")
    for component in components:
        configuration.add(component)
    return configuration.as_model()


def test_a_composed_configuration_is_written_the_way_the_switch_takes_it():
    users = Vlan(name="users", vlan_id=10, vlan_name="users")
    voice = Vlan(name="voice", vlan_id=20, vlan_name="voice phones")
    acl = Ipv4Acl(name="mgmt")
    route = StaticRoute(name="r1", prefix="10.50.0.0/16")
    config = composed(
        users,
        voice,
        HostName(name="h", value="sw1"),
        LoginBanner(name="b", value="Lab switch."),
        acl,
        Ipv4AclEntry(
            name="e1",
            ipv4_acl=acl,
            sequence_id=10,
            action="permit",
            protocol="tcp",
            source_address="10.0.0.0/24",
            destination_address="any",
            destination_port="443",
        ),
        FrontpanelPort(name="p1", index=1, switchport_mode="access", access_vlan=10, dhcp_snooping_trust=True),
        FrontpanelPort(name="p24", index=24, aggregate_id=1, lacp_mode="active"),
        LagInterface(name="lag1", index=100, aggregate_id=1, switchport_mode="trunk", trunk_allowed_vlans=[10, 20]),
        Svi(name="svi20", index=0, vlan=voice, ipv4="10.20.0.1/24"),
        route,
        StaticRouteNextHop(name="nh1", static_route=route, next_hop="192.0.2.1"),
    )

    result = DRIVER.render(config, node("C1300-24P-4X"))
    lines = result.payload.splitlines()

    assert lines == [
        "hostname sw1",
        "banner login ^",
        "Lab switch.",
        "^",
        "!",
        "vlan 10",
        "vlan 20",
        "!",
        "interface vlan 10",
        " name users",
        "!",
        "exit",
        "ip access-list extended mgmt",
        " permit tcp 10.0.0.0 0.0.0.255 any any 443 ace-priority 10",
        "!",
        "exit",
        "interface GigabitEthernet2",
        " switchport mode access",
        " switchport access vlan 10",
        " ip dhcp snooping trust",
        "!",
        "interface TenGigabitEthernet1",
        " channel-group 1 mode auto",
        "!",
        "interface Port-Channel1",
        " switchport mode trunk",
        " switchport trunk allowed vlan 10,20",
        "!",
        "interface vlan 20",
        ' name "voice phones"',
        " ip address 10.20.0.1 255.255.255.0",
        "!",
        "exit",
        "ip route 10.50.0.0 /16 192.0.2.1",
    ]
    # A name moved into its VLAN's interface section is still the VLAN's line.
    voice_lines = [
        lines[n - 1]
        for span in result.metadata.spans
        if span.path[:4] == ["network_instances", "global", "vlans", "voice"]
        for n in range(span.start, span.end + 1)
    ]
    assert ' name "voice phones"' in voice_lines


def test_what_the_switch_cannot_say_is_left_out_rather_than_written_less_strictly():
    acl = Ipv4Acl(name="marked")
    config = composed(
        acl,
        Ipv4AclEntry(name="e1", ipv4_acl=acl, sequence_id=10, action="permit", protocol="ip"),
        Ipv4AclEntry(name="e2", ipv4_acl=acl, sequence_id=20, action="deny", protocol="ip", dscp=46),
        SnmpCommunity(name="c", community="fakecommunity", ipv4acl=ReferenceTo(pointer="acl.ipv4_acls.marked")),
        LoginBanner(name="b", value="^ reload"),
        LocalUser(name="u", username="op", password_hashed="$9$FAKE", password_hash_type=9),
    )

    assert DRIVER.render(config, node()).payload == ""


OBSERVED = """vlan database
vlan 10,20
exit
ip access-list extended mgmt
permit ip any any ace-priority 10
permit ip any any ace-priority 20
deny ip any any ace-priority 30
exit
hostname sw1
ip domain name old.example
username op password encrypted FAKEHASH privilege 15
!
interface vlan 10
 name users
 ip address 192.0.2.2 255.255.255.0
!
interface vlan 20
 name lab
 ip address 10.20.0.1 255.255.255.0
!
interface GigabitEthernet5
 channel-group 1 mode on
!
exit
ip dhcp snooping
ip dhcp snooping vlan 10
ip dhcp snooping vlan 20
ip default-gateway 192.0.2.1
ip route 10.50.0.0 /16 192.0.2.1
"""

USERS = Vlan(name="users", vlan_id=10, vlan_name="users")
LAB = Vlan(name="lab", vlan_id=20, vlan_name="lab")


def patch(*components, prune=False, scope=()):
    """The patch from OBSERVED to the components, for a node managed at the address of `interface vlan 10`."""
    switch = node()
    switch.management_connections = [SimpleNamespace(target_ip="192.0.2.2")]
    diff = ConfigDiffer().diff(
        desired_config=composed(*components), observed_config=DRIVER.parse(OBSERVED, switch).configuration
    )
    result = DRIVER.render_patch(diff.scoped(list(scope), prune), switch)
    unrendered = [".".join(path) for path in result.metadata.unrendered]
    return result.payload.splitlines(), unrendered


def test_nothing_to_change_is_an_empty_patch():
    assert patch(HostName(name="h", value="sw1")) == ([], [])


def test_a_vlan_is_renamed_with_both_its_lines():
    lines, _ = patch(Vlan(name="users", vlan_id=10, vlan_name="people"))

    assert lines == ["vlan 10", "interface vlan 10", " name people"]


def test_what_the_switch_does_not_overwrite_is_cleared():
    lines, _ = patch(DomainName(name="d", value="new.example"), DHCPSnooping(name="s", enabled=True, vlans=[10]))

    assert lines == [
        "no ip domain name",
        "ip domain name new.example",
        "ip dhcp snooping vlan 10",
        "no ip dhcp snooping vlan 20",
    ]


# A port declared without `module_index` is not matched with the switch's and so is an add.
@pytest.mark.parametrize("position", [{"module_index": 0}, {}])
def test_a_port_leaves_its_channel_group_before_it_joins_another(position):
    lines, _ = patch(FrontpanelPort(name="p5", index=4, aggregate_id=2, lacp_mode="active", **position))

    assert lines == ["interface GigabitEthernet5", " no channel-group", " channel-group 2 mode auto"]


def test_a_line_the_port_already_holds_is_not_written_again():
    lines, _ = patch(FrontpanelPort(name="p5", index=4, aggregate_id=1, lacp_mode="on"))

    assert lines == ["interface GigabitEthernet5"]


@pytest.mark.parametrize(
    ("address", "lines"),
    [
        # A second address of one subnet is refused, so the old one goes first.
        ("10.20.0.2/24", [" no ip address 10.20.0.1", " ip address 10.20.0.2 255.255.255.0"]),
        ("10.20.0.1/16", [" no ip address 10.20.0.1", " ip address 10.20.0.1 255.255.0.0"]),
        # One of another subnet is added next to it, so the new one is there before the old one goes.
        ("10.21.0.1/24", [" ip address 10.21.0.1 255.255.255.0", " no ip address 10.20.0.1"]),
    ],
)
def test_an_address_replaces_the_one_there(address, lines):
    written, _ = patch(LAB, Svi(name="svi20", index=0, vlan=LAB, ipv4=address))

    assert written == ["interface vlan 20", *lines]


def test_the_address_the_node_is_managed_at_is_left_alone():
    lines, unrendered = patch(USERS, Svi(name="svi10", index=0, vlan=USERS, ipv4="192.0.2.3/24"))

    assert not any("address" in line for line in lines)
    assert "interfaces.svi10" in unrendered


def test_an_acl_entry_is_replaced_without_losing_one_that_says_the_same():
    acl = Ipv4Acl(name="mgmt")
    entries = [
        Ipv4AclEntry(
            name=f"e{sequence}",
            ipv4_acl=acl,
            sequence_id=sequence,
            action=action,
            protocol=protocol,
            source_address="any",
            destination_address="any",
        )
        for sequence, action, protocol in ((10, "permit", "icmp"), (20, "permit", "ip"), (30, "deny", "ip"))
    ]

    lines, unrendered = patch(acl, *entries)

    assert lines == [
        "ip access-list extended mgmt",
        " no permit ip any any",
        " permit ip any any ace-priority 20",
        " permit icmp any any any any ace-priority 10",
    ]
    assert unrendered == []


def test_pruning_removes_a_vlan_after_its_address_but_never_the_managed_one():
    lines, unrendered = patch(HostName(name="h", value="sw1"), prune=True)

    assert lines == [
        "interface vlan 20",
        " no ip address",
        "exit",
        "no vlan 20",
        "no ip dhcp snooping",
        "no ip dhcp snooping vlan 10",
        "no ip dhcp snooping vlan 20",
        "no ip access-list extended mgmt",
        "no ip route 10.50.0.0 /16 192.0.2.1",
    ]
    assert "network_instances.global.vlans.10" in unrendered
    assert "interfaces.GigabitEthernet5" in unrendered


def test_a_vlan_whose_interface_stays_is_not_removed():
    lines, unrendered = patch(USERS, prune=True, scope=["network_instances"])

    assert "no vlan 20" not in lines
    assert "network_instances.global.vlans.20" in unrendered


def test_a_user_is_written_whole_when_its_password_or_privilege_changes():
    lines, unrendered = patch(LocalUser(name="u", username="op", password="Fake-Passw0rd", privilege=1))

    assert lines == ["username op password Fake-Passw0rd privilege 1"]
    assert unrendered == []


def test_a_port_is_trusted_for_dhcp_snooping_in_its_section():
    lines, _ = patch(
        DHCPSnooping(name="s", enabled=True, vlans=[10, 20]),
        FrontpanelPort(name="p16", index=15, module_index=0, dhcp_snooping_trust=True),
    )

    assert lines == ["interface GigabitEthernet16", " ip dhcp snooping trust"]
