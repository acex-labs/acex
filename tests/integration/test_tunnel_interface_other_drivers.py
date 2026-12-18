"""A tunnel interface and an IPsec tunnel in a configuration do not stop a driver that cannot write them."""

import pytest
from acex_devkit.models.composed_configuration import ComposedConfiguration, SoftwareLoopbackInterface, TunnelInterface
from acex_devkit.models.ipsec import IpsecChild, IpsecIke, IpsecTunnelAttributes
from acex_devkit.models.reference import Reference
from acex_driver_cisco_ios_cli.codec import CiscoIOSCodec
from acex_driver_cisco_iosxe_cli.codec import CiscoIOSXECodec
from acex_driver_cisco_smb_cli.codec import CiscoSMBCodec
from acex_driver_waystream_ibos_cli.codec import WaystreamIBOSCodec

CODECS = [CiscoIOSCodec, CiscoIOSXECodec, CiscoSMBCodec, WaystreamIBOSCodec]


def configuration(tunnel: bool = True) -> ComposedConfiguration:
    config = ComposedConfiguration()
    config.interfaces["loopback1"] = SoftwareLoopbackInterface(index=1, name="loopback1", ipv4="198.18.255.1/32")
    if not tunnel:
        return config
    config.interfaces["to-hq"] = TunnelInterface(
        index=7,
        name="to-hq",
        ipv4="198.18.0.1/32",
        remote_ipv4="198.18.0.2/30",
        ipsec_tunnel=Reference(pointer="ipsec.tunnels.to-hq"),
    )
    config.ipsec.tunnels["to-hq"] = IpsecTunnelAttributes(
        name="to-hq", ike=IpsecIke(version=2, remote_address="198.51.100.10"), child=IpsecChild(auto_negotiate=True)
    )
    return config


@pytest.mark.parametrize("codec", CODECS, ids=lambda codec: codec.__name__)
def test_the_driver_renders_the_rest_as_if_the_tunnel_was_not_there(codec):
    with_tunnel = codec().render(configuration(), None).payload
    without = codec().render(configuration(tunnel=False), None).payload

    assert with_tunnel == without
    assert "to-hq" not in with_tunnel and "198.51.100.10" not in with_tunnel
