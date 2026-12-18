"""IPsec tunnels on a FortiGate: a phase 1, a phase 2 and the interface FortiOS makes with them. Read from `show
full-configuration`, written and patched, and what FortiOS would refuse found before anything is sent. Addresses are
made up."""

import pytest
from acex.configuration.components.interfaces.interfaces import Loopback, Tunnel
from acex.configuration.components.ipsec import IpsecTunnel
from acex.configuration.configuration import Configuration
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.exceptions import RenderingError
from acex_devkit.models.composed_configuration import ComposedConfiguration, TunnelInterface
from acex_devkit.normalizer import MASK
from acex_driver_fortinet_fortios_cli import framing
from acex_driver_fortinet_fortios_cli.codec import FortinetFortiOSCodec

NAME = "to-hq"

DEVICE = """\
config vpn ipsec phase1-interface
    edit "to-hq"
        set type static
        set interface "wan"
        set ip-version 4
        set ike-version 2
        set keylife 86400
        set peertype any
        set net-device disable
        set proposal aes128-sha256 aes256-sha256 aes128gcm-prfsha256 aes256gcm-prfsha384 chacha20poly1305-prfsha256
        set localid ''
        set auto-negotiate enable
        set dhgrp 20 21
        set remote-gw 198.51.100.10
        set psksecret ENC c2VjcmV0
        set keepalive 10
    next
end
config vpn ipsec phase2-interface
    edit "to-hq-Phase2"
        set phase1name "to-hq"
        set proposal aes128-sha1 aes256-sha1 aes128-sha256 aes256-sha256 aes128gcm aes256gcm chacha20poly1305
        set pfs enable
        set dhgrp 20 21
        set auto-negotiate enable
        set keylifeseconds 43200
    next
    edit "other-p2"
        set phase1name "to-hq"
        set proposal aes128-sha1
    next
end
config system interface
    edit "wan"
        set vdom "root"
        set mode dhcp
        set type physical
        set role wan
    next
    edit "naf.root"
        set vdom "root"
        set type tunnel
        set src-check disable
        set snmp-index 8
    next
    edit "ssl.root"
        set vdom "root"
        set type tunnel
        set alias "SSL VPN interface"
        set snmp-index 10
    next
    edit "to-hq"
        set vdom "root"
        set vrf 0
        set ip 198.18.0.1 255.255.255.255
        set allowaccess ping
        set type tunnel
        set remote-ip 198.18.0.2 255.255.255.252
        set snmp-index 13
        set interface "wan"
    next
end
"""

SCOPE = ["ipsec", "interfaces"]
IKE = {
    "version": 2,
    "local_interface": "wan",
    "remote_address": "198.51.100.10",
    "pre_shared_key": "test-key-0001",
    "proposals": [
        "aes128-sha256",
        "aes256-sha256",
        "aes128gcm-prfsha256",
        "aes256gcm-prfsha384",
        "chacha20poly1305-prfsha256",
    ],
    "dh_groups": [20, 21],
}
CHILD = {
    "proposals": [
        "aes128-sha1",
        "aes256-sha1",
        "aes128-sha256",
        "aes256-sha256",
        "aes128gcm",
        "aes256gcm",
        "chacha20poly1305",
    ],
    "dh_groups": [20, 21],
    "auto_negotiate": True,
}


def composed(*components) -> ComposedConfiguration:
    """What the backend hands a driver: composed from components, and through JSON, as it is kept."""
    configuration = Configuration("lab")
    for component in components:
        configuration.add(component)
    model = configuration.as_model()
    return type(model).model_validate_json(model.model_dump_json())


def tunnel(name: str = NAME, ike: dict | None = None, child: dict | None = None, **interface) -> list:
    """An IPsec tunnel and the interface it is made with."""
    ipsec = IpsecTunnel(name=name, ike={**IKE, **(ike or {})}, child={**CHILD, **(child or {})})
    addresses = {"ipv4": "198.18.0.1/32", "remote_ipv4": "198.18.0.2/30", **interface}
    return [ipsec, Tunnel(name=name, index=1, ipsec_tunnel=ipsec, **addresses)]


def declared(**changes) -> ComposedConfiguration:
    return composed(*tunnel(**changes))


def read(text: str = DEVICE):
    """What the worker reads: the text masked, as it is before it is parsed."""
    codec = FortinetFortiOSCodec()
    return codec.parse(codec.mask(codec.normalize(text)), None)


def patch(desired: ComposedConfiguration, observed: str = DEVICE, prune: bool = False):
    codec = FortinetFortiOSCodec()
    diff = ConfigDiffer().diff(desired_config=desired, observed_config=read(observed).configuration)
    return codec.render_patch(diff.scoped(SCOPE, prune), None)


def unmatched(result) -> list[str]:
    return [entry.line.strip() for entry in result.metadata.unmatched]


def test_a_tunnel_is_read_with_its_ike_its_child_and_the_interface_it_is_made_with():
    config = read().configuration

    ike = config.ipsec.tunnels[NAME].ike
    assert Tree.value(ike, "version") == 2
    assert Tree.value(ike, "local_interface") == "wan"
    assert Tree.value(ike, "remote_address") == "198.51.100.10"
    assert Tree.value(ike, "dh_groups") == [20, 21]
    assert Tree.value(ike, "proposals")[:2] == ["aes128-sha256", "aes256-sha256"]
    assert Tree.value(ike, "pre_shared_key") == MASK
    child = config.ipsec.tunnels[NAME].child
    assert Tree.value(child, "proposals")[-1] == "chacha20poly1305"
    assert Tree.value(child, "auto_negotiate") is True
    interface = config.interfaces[NAME]
    assert isinstance(interface, TunnelInterface)
    assert Tree.value(interface, "ipv4") == "198.18.0.1/32"
    assert Tree.value(interface, "remote_ipv4") == "198.18.0.2/30"
    assert interface.ipsec_tunnel.pointer == f"ipsec.tunnels.{NAME}"


def test_the_tunnels_fortios_keeps_for_itself_are_not_read_as_interfaces_of_ours():
    result = read()

    assert list(result.configuration.interfaces) == [NAME]
    assert 'edit "ssl.root"' in unmatched(result)
    assert "set type tunnel" in unmatched(result)


def test_a_phase_2_that_is_not_named_after_its_tunnel_is_not_read_and_is_reported():
    result = read()

    assert 'edit "other-p2"' in unmatched(result)
    assert list(result.configuration.ipsec.tunnels) == [NAME]


def test_a_tunnel_interface_is_read_on_a_line_of_its_own_and_only_when_a_phase_1_has_its_name():
    text = framing.remove(DEVICE).text

    assert 'config system interface edit "to-hq" tunnel' in text.splitlines()
    assert 'config system interface edit "ssl.root" tunnel' not in text.splitlines()
    assert 'config system interface edit "ssl.root"' in text.splitlines()


def test_the_secret_the_device_prints_is_masked_before_it_is_read_and_matches_any_key():
    codec = FortinetFortiOSCodec()
    masked = codec.mask(DEVICE)

    assert "c2VjcmV0" not in masked
    diff = ConfigDiffer().diff(desired_config=declared(), observed_config=codec.parse(masked, None).configuration)
    assert diff.scoped(SCOPE).get_all_changes() == []


def test_what_is_written_reads_back_the_same():
    codec = FortinetFortiOSCodec()
    config = declared()

    rendered = codec.render(config, None).payload
    again = codec.parse(rendered, None)

    assert again.metadata.unmatched == []
    diff = ConfigDiffer().diff(desired_config=config, observed_config=again.configuration)
    assert diff.scoped(SCOPE, True).get_all_changes() == []


def test_a_tunnel_is_written_as_phase_1_then_phase_2_then_its_interface():
    rendered = FortinetFortiOSCodec().render(declared(), None).payload

    assert rendered[rendered.index("config vpn ipsec phase1-interface") :] == (
        "config vpn ipsec phase1-interface\n"
        '    edit "to-hq"\n'
        '        set interface "wan"\n'
        "        set ike-version 2\n"
        "        set proposal aes128-sha256 aes256-sha256 aes128gcm-prfsha256 aes256gcm-prfsha384 "
        "chacha20poly1305-prfsha256\n"
        "        set dhgrp 20 21\n"
        "        set remote-gw 198.51.100.10\n"
        '        set psksecret "test-key-0001"\n'
        "    next\n"
        "end\n"
        "config vpn ipsec phase2-interface\n"
        '    edit "to-hq-Phase2"\n'
        '        set phase1name "to-hq"\n'
        "        set proposal aes128-sha1 aes256-sha1 aes128-sha256 aes256-sha256 aes128gcm aes256gcm "
        "chacha20poly1305\n"
        "        set dhgrp 20 21\n"
        "        set auto-negotiate enable\n"
        "    next\n"
        "end\n"
        "config system interface\n"
        '    edit "to-hq"\n'
        "        set type tunnel\n"
        "        set ip 198.18.0.1 255.255.255.255\n"
        "        set remote-ip 198.18.0.2 255.255.255.252\n"
        "    next\n"
        "end"
    )


def test_a_device_that_already_matches_gets_an_empty_patch():
    result = patch(declared())

    assert (result.payload, result.metadata.unrendered) == ("", [])


def test_a_new_tunnel_is_sent_as_phase_1_phase_2_and_the_interface_in_that_order():
    result = patch(declared(), observed='config system global\n    set hostname "FGT-1"\nend\n')

    assert result.payload == (
        "config vpn ipsec phase1-interface\n"
        '    edit "to-hq"\n'
        '        set interface "wan"\n'
        "        set ike-version 2\n"
        "        set proposal aes128-sha256 aes256-sha256 aes128gcm-prfsha256 aes256gcm-prfsha384 "
        "chacha20poly1305-prfsha256\n"
        "        set dhgrp 20 21\n"
        "        set remote-gw 198.51.100.10\n"
        '        set psksecret "test-key-0001"\n'
        "    next\n"
        "end\n"
        "config vpn ipsec phase2-interface\n"
        '    edit "to-hq-Phase2"\n'
        '        set phase1name "to-hq"\n'
        "        set proposal aes128-sha1 aes256-sha1 aes128-sha256 aes256-sha256 aes128gcm aes256gcm "
        "chacha20poly1305\n"
        "        set dhgrp 20 21\n"
        "        set auto-negotiate enable\n"
        "    next\n"
        "end\n"
        "config system interface\n"
        '    edit "to-hq"\n'
        "        set type tunnel\n"
        '        set vdom "root"\n'
        "        set ip 198.18.0.1 255.255.255.255\n"
        "        set remote-ip 198.18.0.2 255.255.255.252\n"
        "    next\n"
        "end"
    )
    assert result.metadata.unrendered == []


def test_a_changed_proposal_is_patched_alone_in_its_own_phase():
    result = patch(declared(ike={"proposals": ["aes256-sha256"]}, child={"auto_negotiate": False}))

    assert result.payload == (
        "config vpn ipsec phase1-interface\n"
        '    edit "to-hq"\n'
        "        set proposal aes256-sha256\n"
        "    next\n"
        "end\n"
        "config vpn ipsec phase2-interface\n"
        '    edit "to-hq-Phase2"\n'
        "        set auto-negotiate disable\n"
        "    next\n"
        "end"
    )
    assert result.metadata.unrendered == []


def test_a_changed_address_on_the_interface_is_patched_alone():
    result = patch(declared(ipv4="198.18.0.9/32"))

    assert result.payload == (
        'config system interface\n    edit "to-hq"\n        set ip 198.18.0.9 255.255.255.255\n    next\nend'
    )


def test_a_changed_key_is_not_a_difference_since_the_device_never_shows_it():
    assert patch(declared(ike={"pre_shared_key": "another-key-9"})).payload == ""


def test_a_tunnel_without_a_child_is_written_with_no_phase_2_and_nothing_is_left_out_of_the_patch():
    ipsec = IpsecTunnel(name=NAME, ike=IKE, child={"proposals": ["aes128-sha256"]})
    config = composed(ipsec)

    assert "phase2-interface" in FortinetFortiOSCodec().render(config, None).payload
    bare = composed(ipsec).model_copy(deep=True)
    bare.ipsec.tunnels[NAME].child = None
    result = FortinetFortiOSCodec().render(bare, None)
    assert "phase2-interface" not in result.payload
    assert patch(bare, observed='config system global\n    set hostname "FGT-1"\nend\n').metadata.unrendered == []


def test_a_tunnel_that_is_gone_is_deleted_phase_2_first_and_takes_its_interface_along_when_pruned():
    result = patch(composed(), prune=True)

    assert result.payload == (
        "config vpn ipsec phase2-interface\n"
        '    delete "to-hq-Phase2"\n'
        "end\n"
        "config vpn ipsec phase1-interface\n"
        '    delete "to-hq"\n'
        "end"
    )
    assert result.metadata.unrendered == []


def test_nothing_is_deleted_without_prune():
    assert patch(composed()).payload == ""


def test_a_child_that_is_gone_from_a_tunnel_that_stays_deletes_the_phase_2_alone():
    ipsec = IpsecTunnel(name=NAME, ike=IKE, child={"proposals": ["aes128-sha256"]})
    desired = composed(
        ipsec, Tunnel(name=NAME, index=1, ipsec_tunnel=ipsec, ipv4="198.18.0.1/32", remote_ipv4="198.18.0.2/30")
    )
    desired.ipsec.tunnels[NAME].child = None

    result = patch(desired, prune=True)

    assert result.payload == 'config vpn ipsec phase2-interface\n    delete "to-hq-Phase2"\nend'


def test_a_tunnel_replaced_by_another_to_the_same_peer_is_deleted_before_the_other_is_made():
    result = patch(declared(name="to-hq2"), prune=True)

    assert result.payload.index('delete "to-hq"') < result.payload.index('edit "to-hq2"')


def test_the_key_is_masked_in_a_patch_that_is_shown():
    codec = FortinetFortiOSCodec()
    result = patch(declared(), observed='config system global\n    set hostname "FGT-1"\nend\n')

    assert "test-key-0001" in result.payload
    assert "test-key-0001" not in codec.mask(result.payload)


def test_an_interface_alone_is_not_written_when_the_device_has_no_tunnel_for_it():
    diff = ConfigDiffer().diff(
        desired_config=declared(),
        observed_config=read('config system global\n    set hostname "FGT-1"\nend\n').configuration,
    )

    with pytest.raises(RenderingError, match="the device has no IPsec tunnel 'to-hq'"):
        FortinetFortiOSCodec().render_patch(diff.scoped(["interfaces"]), None)


def test_a_name_longer_than_fortios_takes_is_refused_before_anything_is_sent():
    with pytest.raises(RenderingError, match="at most 15 characters in a tunnel name, this has 16"):
        FortinetFortiOSCodec().render(declared(name="sixteen-chars-xx"), None)


def test_two_tunnels_to_the_same_peer_from_the_same_interface_are_refused():
    first, second = tunnel(name="one"), tunnel(name="two")
    config = composed(*first, *second)

    with pytest.raises(RenderingError, match="all go to 198.51.100.10 from wan"):
        FortinetFortiOSCodec().render(config, None)


def test_a_tunnel_interface_must_be_named_after_its_tunnel():
    ipsec = IpsecTunnel(name=NAME, ike=IKE, child=CHILD)
    config = composed(ipsec, Tunnel(name="other", index=1, ipsec_tunnel=ipsec))

    with pytest.raises(RenderingError, match="has to be named 'to-hq'"):
        FortinetFortiOSCodec().render(config, None)


def test_a_tunnel_interface_must_point_at_a_tunnel():
    config = composed(Tunnel(name=NAME, index=1, ipv4="198.18.0.1/32"))

    with pytest.raises(RenderingError, match="has to point at one"):
        FortinetFortiOSCodec().render(config, None)


def test_every_problem_is_reported_at_once():
    config = composed(*tunnel(name="one"), *tunnel(name="sixteen-chars-xx"), Tunnel(name="loose", index=2))

    with pytest.raises(RenderingError) as error:
        FortinetFortiOSCodec().render(config, None)

    message = str(error.value)
    assert "at most 15 characters in a tunnel name" in message
    assert "all go to 198.51.100.10 from wan" in message
    assert "'loose'" in message and "has to point at one" in message


def test_a_patch_is_not_stopped_by_a_tunnel_it_does_not_touch():
    # Two tunnels to one peer is wrong, but a patch that only changes an address on a third is not what it is about.
    broken = composed(
        *tunnel(name="one"), *tunnel(name="two"), Loopback(name="loopback0", index=0, ipv4="198.18.255.9/32")
    )
    observed = 'config system global\n    set hostname "FGT-1"\nend\n'
    diff = ConfigDiffer().diff(desired_config=broken, observed_config=read(observed).configuration)

    assert FortinetFortiOSCodec().render_patch(diff.scoped(["interfaces.loopback0"]), None).payload != ""
    with pytest.raises(RenderingError):
        FortinetFortiOSCodec().render_patch(diff.scoped(["ipsec"]), None)
