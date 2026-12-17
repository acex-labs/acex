"""VLAN interfaces and loopbacks on a FortiGate: read from `show full-configuration`, written and patched. Addresses
are made up."""

import pytest
from acex.configuration.components.augments.fortinet import FortinetFortiOSInterface
from acex.configuration.components.interfaces.interfaces import FrontpanelPort, Loopback, Subinterface
from acex.configuration.components.vlan.vlan import Vlan
from acex.configuration.configuration import Configuration
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.models.composed_configuration import ComposedConfiguration
from acex_driver_fortinet_fortios_cli import framing
from acex_driver_fortinet_fortios_cli.codec import FortinetFortiOSCodec

DEVICE = """\
config system interface
    edit "wan"
        set vdom "root"
        set mode dhcp
        set allowaccess ping
        set type physical
        set role wan
        config ipv6
            set ip6-mode static
        end
    next
    edit "lan"
        set vdom "root"
        set ip 198.18.9.1 255.255.255.0
        set type hard-switch
        set role lan
    next
    edit "MGMT-to-Core"
        set vdom "root"
        set vrf 0
        set mode static
        set ip 198.18.0.0 255.255.255.254
        set allowaccess ping ssh
        set status up
        set type vlan
        set description "core \\"uplink\\""
        set role lan
        set interface "lan"
        set vlanid 101
    next
    edit "loopback0"
        set vdom "root"
        set ip 198.18.255.1 255.255.255.255
        set allowaccess ping https ssh snmp
        set type loopback
        set role lan
    next
    edit "mgmt-loopback"
        set vdom "root"
        set ip 198.18.255.2 255.255.255.255
        set type loopback
    next
end
config system global
    set hostname "FGT-1"
end
"""

# The same interfaces as the mapper reads them: each on a line of its own, without its type line and closing lines.
MAPPER_TEXT = """\
config system interface edit "wan"
 set vdom "root"
 set mode dhcp
 set allowaccess ping
 set type physical
 set role wan
 config ipv6
  set ip6-mode static
config system interface edit "lan"
 set vdom "root"
 set ip 198.18.9.1 255.255.255.0
 set type hard-switch
 set role lan
config system interface edit "MGMT-to-Core" vlan
 set vdom "root"
 set vrf 0
 set mode static
 set ip 198.18.0.0 255.255.255.254
 set allowaccess ping ssh
 set status up
 set description "core \\"uplink\\""
 set role lan
 set interface "lan"
 set vlanid 101
config system interface edit "loopback0" loopback
 set vdom "root"
 set ip 198.18.255.1 255.255.255.255
 set allowaccess ping https ssh snmp
 set role lan
config system interface edit "mgmt-loopback" loopback
 set vdom "root"
 set ip 198.18.255.2 255.255.255.255
config system global
 set hostname "FGT-1"
"""

AUGMENT = "fortinet_fortios_interface"


def composed(*components) -> ComposedConfiguration:
    """What the backend hands a driver: composed from components, and through JSON, as it is kept."""
    configuration = Configuration("lab")
    for component in components:
        configuration.add(component)
    model = configuration.as_model()
    return type(model).model_validate_json(model.model_dump_json())


def declared(
    description: str | None = 'core "uplink"',
    allowaccess: tuple[str, ...] = ("ping", "ssh"),
    enabled: bool | None = None,
    more: bool = False,
    wan: bool = False,
) -> ComposedConfiguration:
    """The VLAN and the loopback the device holds, and with `more` one of each it doesn't."""
    core = Vlan(name="core", vlan_id=101)
    vlan = Subinterface(
        name="MGMT-to-Core", index=101, vlan=core, ipv4="198.18.0.0/31", description=description, enabled=enabled
    )
    loopback = Loopback(name="loopback0", index=0, ipv4="198.18.255.1/32")
    components = [
        core,
        vlan,
        FortinetFortiOSInterface(target=vlan, parent="lan", role="lan", allowaccess=list(allowaccess)),
        loopback,
        FortinetFortiOSInterface(target=loopback, role="lan", allowaccess=["ping", "https", "ssh", "snmp"]),
    ]
    if more:
        staff = Vlan(name="staff", vlan_id=102)
        second = Subinterface(name="Staff-to-Core", index=102, vlan=staff, ipv4="198.18.0.2/31")
        management = Loopback(name="loopback1", index=1, ipv4="198.18.255.3/32")
        components += [
            staff,
            second,
            FortinetFortiOSInterface(target=second, parent="lan", role="lan"),
            management,
        ]
    if wan:
        components.append(FrontpanelPort(name="port1", index=1))
    return composed(*components)


def read(text: str = DEVICE):
    return FortinetFortiOSCodec().parse(text, None)


def patch(desired: ComposedConfiguration, observed: str = DEVICE, prune: bool = False):
    codec = FortinetFortiOSCodec()
    diff = ConfigDiffer().diff(desired_config=desired, observed_config=read(observed).configuration)
    return codec.render_patch(diff.scoped(["interfaces"], prune), None)


def test_each_interface_is_read_on_a_line_of_its_own_with_what_kind_it_is():
    assert framing.remove(DEVICE).text == MAPPER_TEXT


def test_an_interface_is_written_on_two_lines_with_its_type_after_them_and_those_that_follow_share_the_first():
    text = (
        'config system interface edit "loopback0" loopback\n'
        " set ip 198.18.255.1 255.255.255.255\n"
        'config system interface edit "MGMT-to-Core" vlan\n'
        " set vlanid 101\n"
        "config system global\n"
        ' set hostname "FGT-1"\n'
    )

    assert framing.insert(text).text == (
        "config system interface\n"
        '    edit "loopback0"\n'
        "        set type loopback\n"
        "        set ip 198.18.255.1 255.255.255.255\n"
        "    next\n"
        '    edit "MGMT-to-Core"\n'
        "        set type vlan\n"
        "        set vlanid 101\n"
        "    next\n"
        "end\n"
        "config system global\n"
        '    set hostname "FGT-1"\n'
        "end\n"
    )


def test_a_table_of_interfaces_in_a_part_of_the_text_is_left_as_it_is():
    nested = (
        "config global\n"
        "    config system interface\n"
        '        edit "lan"\n'
        "            set type vlan\n"
        "        next\n"
        "    end\n"
        "end\n"
    )

    assert framing.remove(nested).text == 'config global\n config system interface\n  edit "lan"\n   set type vlan\n'


def test_the_interfaces_of_a_device_are_a_vlan_and_a_loopback_and_what_the_syntax_has_no_line_for_is_unmatched():
    result = read()
    interfaces = result.configuration.interfaces

    assert list(interfaces) == ["MGMT-to-Core", "loopback0"]
    vlan, loopback = interfaces.values()
    assert (vlan.type, Tree.value(vlan, "vlan_id"), Tree.value(vlan, "ipv4")) == ("subinterface", 101, "198.18.0.0/31")
    assert Tree.value(vlan, "description") == 'core "uplink"'
    assert Tree.value(vlan, "enabled") is True
    assert vlan.augments[AUGMENT].parent.value == "lan"
    assert vlan.augments[AUGMENT].role.value == "lan"
    assert vlan.augments[AUGMENT].allowaccess.value == ["ping", "ssh"]
    assert (loopback.type, Tree.value(loopback, "index"), Tree.value(loopback, "ipv4")) == (
        "softwareLoopback",
        0,
        "198.18.255.1/32",
    )
    assert Tree.value(loopback, "name") == "loopback0"
    assert loopback.augments[AUGMENT].allowaccess.value == ["https", "ping", "snmp", "ssh"]
    unmatched = [(entry.line, entry.parents) for entry in result.metadata.unmatched]
    # The other interfaces are not read, and a loopback that is not named by its index is not one ACEX has.
    assert ('    edit "wan"', ["config system interface"]) in unmatched
    assert ("        set type hard-switch", ["config system interface", '    edit "lan"']) in unmatched
    assert ('    edit "mgmt-loopback"', ["config system interface"]) in unmatched
    assert (
        "            set ip6-mode static",
        ["config system interface", '    edit "wan"', "        config ipv6"],
    ) in (unmatched)
    assert ('        set vdom "root"', ["config system interface", '    edit "MGMT-to-Core"']) in unmatched
    assert not any(line.strip() == "set type vlan" for line, _ in unmatched)


def test_an_interface_span_covers_its_lines_and_its_closing_line():
    spans = {tuple(span.path): span for span in read().metadata.spans}
    lines = DEVICE.splitlines()

    vlan, loopback = spans[("interfaces", "MGMT-to-Core")], spans[("interfaces", "loopback0")]
    assert (vlan.start, vlan.end) == (18, 30)
    assert (loopback.start, loopback.end) == (31, 37)
    assert lines[vlan.start - 1].strip() == 'edit "MGMT-to-Core"'
    assert lines[vlan.end - 1].strip() == "next"


def test_interfaces_are_written_in_one_table_with_their_type_first():
    rendered = FortinetFortiOSCodec().render(declared(enabled=False), None).payload

    assert rendered[rendered.index("config system interface") :] == (
        "config system interface\n"
        '    edit "MGMT-to-Core"\n'
        "        set type vlan\n"
        "        set role lan\n"
        '        set interface "lan"\n'
        "        set allowaccess ping ssh\n"
        "        set vlanid 101\n"
        '        set description "core \\"uplink\\""\n'
        "        set ip 198.18.0.0 255.255.255.254\n"
        "        set status down\n"
        "    next\n"
        '    edit "loopback0"\n'
        "        set type loopback\n"
        "        set role lan\n"
        "        set allowaccess https ping snmp ssh\n"
        "        set ip 198.18.255.1 255.255.255.255\n"
        "    next\n"
        "end"
    )


def test_what_is_written_reads_back_the_same():
    codec = FortinetFortiOSCodec()
    config = declared(enabled=False)

    again = codec.parse(codec.render(config, None).payload, None)

    changes = (
        ConfigDiffer().diff(desired_config=config, observed_config=again.configuration).scoped(["interfaces"], True)
    )
    assert changes.get_all_changes() == []
    assert Tree.value(again.configuration.interfaces["MGMT-to-Core"], "enabled") is False
    assert again.metadata.unmatched == []


def test_a_device_that_already_matches_gets_an_empty_patch():
    result = patch(declared())

    assert (result.payload, result.metadata.unrendered) == ("", [])


def test_a_changed_setting_is_patched_alone_with_the_type_of_its_interface():
    result = patch(declared(description="changed"))

    assert result.payload == (
        'config system interface\n    edit "MGMT-to-Core"\n        set type vlan\n'
        '        set description "changed"\n    next\nend'
    )
    assert result.metadata.unrendered == []


def test_a_changed_augment_is_patched_whole():
    result = patch(declared(allowaccess=("ping", "https")))

    assert result.payload == (
        'config system interface\n    edit "MGMT-to-Core"\n        set type vlan\n        set role lan\n'
        '        set interface "lan"\n        set allowaccess https ping\n    next\nend'
    )
    assert result.metadata.unrendered == []


def test_new_interfaces_are_written_whole_in_one_table_and_in_a_vdom():
    result = patch(declared(more=True))

    assert result.payload == (
        "config system interface\n"
        '    edit "Staff-to-Core"\n'
        "        set type vlan\n"
        '        set vdom "root"\n'
        "        set role lan\n"
        '        set interface "lan"\n'
        "        unset allowaccess\n"
        "        set vlanid 102\n"
        "        set ip 198.18.0.2 255.255.255.254\n"
        "    next\n"
        '    edit "loopback1"\n'
        "        set type loopback\n"
        '        set vdom "root"\n'
        "        set ip 198.18.255.3 255.255.255.255\n"
        "    next\n"
        "end"
    )
    assert result.metadata.unrendered == []
    written = FortinetFortiOSCodec().parse(result.payload, None).configuration.interfaces
    assert list(written) == ["Staff-to-Core", "loopback1"]


def test_an_interface_the_device_has_with_no_role_or_services_is_given_them():
    bare = (
        DEVICE.replace("        set allowaccess ping ssh\n", "        unset allowaccess\n", 1)
        .replace("        set role lan\n", "        set role undefined\n", 1)
        .replace('        set interface "lan"\n', "")
    )

    result = patch(declared(), bare)

    assert result.payload == (
        'config system interface\n    edit "MGMT-to-Core"\n        set type vlan\n        set role lan\n'
        '        set interface "lan"\n        set allowaccess ping ssh\n    next\nend'
    )
    assert result.metadata.unrendered == []


def test_what_the_augment_leaves_out_is_reset_on_the_device():
    vlan = Vlan(name="core", vlan_id=101)
    interface = Subinterface(name="MGMT-to-Core", index=101, vlan=vlan, ipv4="198.18.0.0/31")
    desired = composed(vlan, interface, FortinetFortiOSInterface(target=interface, parent="lan"))

    result = patch(desired)

    assert result.payload == (
        'config system interface\n    edit "MGMT-to-Core"\n        set type vlan\n        set role undefined\n'
        '        set interface "lan"\n        unset allowaccess\n    next\nend'
    )


def test_what_the_components_bring_beside_the_interfaces_is_not_written():
    desired = declared(more=True)
    diff = ConfigDiffer().diff(desired_config=desired, observed_config=read().configuration)

    everything = FortinetFortiOSCodec().render_patch(diff.scoped([], False), None)

    # The VLAN a subinterface is made from, and the interfaces being in the global VRF, are not FortiOS settings.
    assert everything.payload == patch(desired).payload
    assert {path[0] for path in everything.metadata.unrendered} == {"network_instances"}


def test_an_interface_is_never_removed():
    pruned = patch(ComposedConfiguration(), prune=True)

    assert pruned.payload == ""
    assert ["interfaces", "MGMT-to-Core"] in pruned.metadata.unrendered
    assert ["interfaces", "loopback0"] in pruned.metadata.unrendered
    assert patch(ComposedConfiguration()).payload == ""


def test_an_interface_that_is_not_a_vlan_or_a_loopback_is_left_unrendered():
    result = patch(declared(wan=True))

    assert result.payload == ""
    assert result.metadata.unrendered == [["interfaces", "port1"]]


@pytest.mark.parametrize("name", ["loopback", "lo0", "Loopback0", "mgmt-loopback", "loopback0a"])
def test_only_a_loopback_named_by_its_index_is_read(name):
    text = DEVICE.replace('edit "loopback0"', f'edit "{name}"')

    assert "loopback0" not in read(text).configuration.interfaces
    assert name not in read(text).configuration.interfaces
