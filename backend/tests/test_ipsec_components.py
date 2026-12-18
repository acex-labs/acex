import pytest
from acex.configuration.components.interfaces import Tunnel
from acex.configuration.components.ipsec import IpsecTunnel
from acex.configuration.configuration import Configuration
from acex_devkit.models.composed_configuration import ComposedConfiguration, TunnelInterface

IKE = {
    "version": 2,
    "local_interface": "wan",
    "remote_address": "198.51.100.10",
    "pre_shared_key": "test-key-0001",
    "proposals": ["aes128-sha256", "aes256gcm-prfsha384"],
    "dh_groups": [20, 21],
}
CHILD = {"proposals": ["aes128-sha256", "aes256gcm"], "dh_groups": [20], "auto_negotiate": True}


def make(ike: dict | None = None, child: dict | None = None, **kwargs) -> IpsecTunnel:
    return IpsecTunnel(name="to-hq", ike={**IKE, **(ike or {})}, child={**CHILD, **(child or {})}, **kwargs)


def refused(**kwargs) -> str:
    with pytest.raises(ValueError) as error:
        make(**kwargs)
    return str(error.value)


def test_a_complete_tunnel_is_made():
    assert make().model.ike.version.value == 2


def test_a_tunnel_that_a_device_could_not_bring_up_is_refused_with_everything_it_lacks_named_at_once():
    with pytest.raises(ValueError) as error:
        IpsecTunnel(name="to-hq")

    for field in ("ike.version", "ike.local_interface", "ike.remote_address", "ike.pre_shared_key", "ike.proposals"):
        assert field in str(error.value)
    assert "ike.dh_groups" in str(error.value) and "child.proposals" in str(error.value)


def test_every_wrong_value_is_reported_in_one_message():
    message = refused(
        ike={"version": 3, "remote_address": "999.1.1.1", "pre_shared_key": "abc", "dh_groups": [3, 20, 20]},
        child={"proposals": []},
    )

    assert "ike.version is 3" in message
    assert "ike.remote_address '999.1.1.1' is not an IP address" in message
    assert "ike.pre_shared_key must be at least 6 characters" in message
    assert "no such Diffie-Hellman group 3" in message
    assert "ike.dh_groups lists 20 more than once" in message
    assert "child.proposals must be a list with at least one entry" in message


@pytest.mark.parametrize("address", ["0.0.0.0", "::", "example.com", "198.51.100", "", "198.51.100.10/24"])
def test_the_peer_must_be_an_ip_address_of_a_peer(address):
    assert "ike.remote_address" in refused(ike={"remote_address": address})


@pytest.mark.parametrize("address", ["198.51.100.10", "2001:db8::1"])
def test_the_peer_can_be_an_ipv4_or_an_ipv6_address(address):
    assert make(ike={"remote_address": address}).model.ike.remote_address.value == address


@pytest.mark.parametrize(
    ("proposal", "why"),
    [
        ("aes128", "needs an integrity algorithm"),
        ("aes128-sha999", "needs an integrity algorithm"),
        ("rot13-sha256", "unknown encryption 'rot13'"),
        ("aes128gcm-sha256", "names the hash of the key exchange"),
        ("aes128gcm", "names the hash of the key exchange"),
        ("aes128gcm-prfmd5", "names the hash of the key exchange"),
        ("AES128-sha256", "unknown encryption 'AES128'"),
        ("", "unknown encryption ''"),
    ],
)
def test_an_ike_proposal_is_an_algorithm_and_a_hash_or_an_aead_algorithm_with_the_prf_of_its_key_exchange(
    proposal, why
):
    message = refused(ike={"proposals": [proposal]})

    assert "ike.proposals" in message and why in message


@pytest.mark.parametrize(
    ("proposal", "why"),
    [
        ("aes128gcm-sha256", "has no integrity algorithm"),
        ("aes128", "needs an integrity algorithm"),
        ("aes128-prfsha256", "needs"),
    ],
)
def test_a_child_proposal_is_an_algorithm_and_a_hash_or_an_aead_algorithm_alone(proposal, why):
    message = refused(child={"proposals": [proposal]})

    assert "child.proposals" in message and why in message


def test_the_proposals_that_are_taken_are_taken():
    ike = [
        "aes128-sha1",
        "aes192-sha256",
        "aes256-sha384",
        "3des-sha1",
        "chacha20poly1305-prfsha512",
        "aes128gcm-prfsha1",
    ]
    child = ["aes128-md5", "aes256-sha512", "aes128gcm", "aes256gcm", "chacha20poly1305"]

    assert make(ike={"proposals": ike}, child={"proposals": child})


def test_aead_algorithms_need_ike_version_2():
    message = refused(ike={"version": 1, "proposals": ["aes128gcm-prfsha256"]})

    assert "gcm and chacha20poly1305 are for IKE version 2" in message
    assert make(ike={"version": 1, "proposals": ["aes128-sha256"]})


def test_a_proposal_listed_twice_is_refused():
    assert "ike.proposals lists aes128-sha256 more than once" in refused(
        ike={"proposals": ["aes128-sha256", "aes128-sha256"]}
    )


def test_a_key_must_be_long_enough_and_hold_no_control_character():
    assert "at least 6 characters" in refused(ike={"pre_shared_key": "12345"})
    assert "control character" in refused(ike={"pre_shared_key": "line\nbreak"})
    assert make(ike={"pre_shared_key": "123456"})


@pytest.mark.parametrize("name", ["", "-lead", "with space", "dot.ted", 'quote"d', "ünï"])
def test_a_tunnel_name_is_letters_digits_dash_and_underscore(name):
    with pytest.raises(ValueError, match="tunnel name"):
        IpsecTunnel(name=name, ike=IKE, child=CHILD)


def test_the_interface_of_a_tunnel_points_at_it_and_carries_the_addresses():
    configuration = Configuration("lab")
    tunnel = make()
    configuration.add(tunnel)
    configuration.add(
        Tunnel(name="to-hq", index=1, ipsec_tunnel=tunnel, ipv4="198.18.0.1/32", remote_ipv4="198.18.0.2/30")
    )

    model = configuration.as_model()
    again = ComposedConfiguration.model_validate_json(model.model_dump_json())

    interface = again.interfaces["to-hq"]
    assert isinstance(interface, TunnelInterface) and interface.type == "tunnel"
    assert interface.ipsec_tunnel.pointer == "ipsec.tunnels.to-hq"
    assert interface.remote_ipv4.value == "198.18.0.2/30"
    assert again.ipsec.tunnels["to-hq"].child.auto_negotiate.value is True


def test_an_interface_pointing_at_a_tunnel_that_was_never_added_says_so():
    configuration = Configuration("lab")
    configuration.add(Tunnel(name="to-hq", index=1, ipsec_tunnel=make()))

    with pytest.raises(ValueError, match="points at ipsec.tunnels.to-hq, which is not in the configuration"):
        configuration.as_model()


def test_a_tunnel_interface_can_point_at_its_tunnel_by_name():
    configuration = Configuration("lab")
    configuration.add(make())
    configuration.add(Tunnel(name="to-hq", index=1, ipsec_tunnel="to-hq"))

    assert configuration.as_model().interfaces["to-hq"].ipsec_tunnel.pointer == "ipsec.tunnels.to-hq"


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"ipv4": "198.18.0.1"}, "ipv4 '198.18.0.1' must be an IPv4 address with its prefix length"),
        ({"ipv4": "999.18.0.1/32"}, "is not an IPv4 address with a prefix length"),
        ({"ipv4": "0.0.0.0/32"}, "is not an address an interface can have"),
        ({"ipv4": "198.18.0.1/32", "remote_ipv4": "198.18.0.2"}, "remote_ipv4 '198.18.0.2' must be an IPv4 address"),
        ({"remote_ipv4": "198.18.0.2/30"}, "so ipv4 must be given too"),
        ({"ipv4": "198.18.0.1/32", "remote_ipv4": "198.18.0.1/30"}, "the two ends need different addresses"),
    ],
)
def test_the_addresses_of_a_tunnel_interface_are_checked(kwargs, why):
    with pytest.raises(ValueError, match="cannot be made") as error:
        Tunnel(name="to-hq", index=1, **kwargs)

    assert why in str(error.value)


def test_a_tunnel_interface_without_addresses_is_made():
    assert Tunnel(name="to-hq", index=1).model.type == "tunnel"
