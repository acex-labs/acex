"""The VLANs a Cisco IOS / IOS XE transport adds to the running config it reads from `show vlan brief`."""

import pytest
from acex_driver_cisco_ios_cli.transport.transport import CiscoIOSTransport
from acex_driver_cisco_iosxe_cli.transport.transport import CiscoIOSXETransport

# VLAN 1 and 1002-1005 are as an L2 IOL switch (IOS XE 17.15.1) printed them unconfigured; 10 and 20 are added.
SHOW_VLAN_BRIEF = """\
VLAN Name                             Status    Ports
---- -------------------------------- --------- -------------------------------
1    default                          active    Et0/1, Et0/2, Et0/3
10   users                            active    Et1/0
20   voice                            active
1002 fddi-default                     act/unsup
1003 token-ring-default               act/unsup
1004 fddinet-default                  act/unsup
1005 trnet-default                    act/unsup
"""


@pytest.fixture(params=[CiscoIOSXETransport, CiscoIOSTransport], ids=["iosxe", "ios"])
def vlan_config(request):
    return request.param.vlan_config


def test_the_vlans_a_switch_always_holds_are_not_read(vlan_config):
    lines = vlan_config(SHOW_VLAN_BRIEF)

    assert [line for line in lines if line.startswith("vlan ")] == ["vlan 10", "vlan 20"]


def test_the_others_keep_their_names(vlan_config):
    assert vlan_config(SHOW_VLAN_BRIEF) == ["vlan 10", " name users", "vlan 20", " name voice"]


def test_a_switch_with_only_its_own_vlans_reads_none(vlan_config):
    untouched = "\n".join(line for line in SHOW_VLAN_BRIEF.splitlines() if not line.startswith(("10 ", "20 ")))

    assert vlan_config(untouched) == []


def test_vlans_next_to_the_ones_it_holds_are_read(vlan_config):
    output = "2    edge-a   active\n1001 edge-b   active\n1006 edge-c   active\n"

    assert vlan_config(output) == ["vlan 2", " name edge-a", "vlan 1001", " name edge-b", "vlan 1006", " name edge-c"]
