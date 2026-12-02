"""
What the Cisco drivers mask before a collected configuration is stored. Every value here is made up: a SECRET that is
still there after masking is a leak.
"""

import pytest
from acex_driver_cisco_ios_classic_cli.normalizer import CiscoIOSNormalizer as ClassicNormalizer
from acex_driver_cisco_ioscli.normalizer import CiscoIOSNormalizer

M = "<REDACTED>"


@pytest.fixture(params=[CiscoIOSNormalizer, ClassicNormalizer], ids=["iosxe", "ios"])
def normalizer(request):
    return request.param()


@pytest.mark.parametrize(
    ("line", "masked"),
    [
        (
            "snmp-server user ops network-admin auth md5 0xSECRET1 priv aes-128 0xSECRET2 localizedkey",
            f"snmp-server user ops network-admin auth md5 {M} priv aes-128 {M} localizedkey",
        ),
        (
            "snmp-server user ops GRP v3 auth sha SECRET1 priv aes 128 SECRET2",
            f"snmp-server user ops GRP v3 auth sha {M} priv aes 128 {M}",
        ),
        (
            "snmp-server user ops network-admin auth sha-256 0xSECRET1 priv 0xSECRET2 localizedkey",
            f"snmp-server user ops network-admin auth sha-256 {M} priv {M} localizedkey",
        ),
        ("snmp-server user ops GRP v3 auth sha SECRET", f"snmp-server user ops GRP v3 auth sha {M}"),
        ("snmp-server host 192.0.2.9 version 2c SECRET", f"snmp-server host 192.0.2.9 version 2c {M}"),
        (
            "snmp-server host 192.0.2.9 traps version 2c SECRET udp-port 162",
            f"snmp-server host 192.0.2.9 traps version 2c {M} udp-port 162",
        ),
        ("snmp-server host 192.0.2.9 SECRET", f"snmp-server host 192.0.2.9 {M}"),
        ('tacacs-server key 7 "SECRET"', f"tacacs-server key 7 {M}"),
        ("tacacs-server host 192.0.2.1 key 7 SECRET", f"tacacs-server host 192.0.2.1 key 7 {M}"),
        ("radius-server key SECRET", f"radius-server key {M}"),
        (
            'radius-server host 192.0.2.1 key 7 "SECRET" authentication accounting',
            f"radius-server host 192.0.2.1 key 7 {M} authentication accounting",
        ),
        (" server-key 7 SECRET", f" server-key 7 {M}"),
        (" password 7 SECRET", f" password 7 {M}"),
        (" password SECRET", f" password {M}"),
        ("  password 3 SECRET", f"  password 3 {M}"),
        (" ppp chap password 7 SECRET", f" ppp chap password 7 {M}"),
        ("  key-string 7 SECRET", f"  key-string 7 {M}"),
        ("    authentication md5 key-string 7 SECRET", f"    authentication md5 key-string 7 {M}"),
        (" standby 1 authentication md5 key-string 7 SECRET", f" standby 1 authentication md5 key-string 7 {M}"),
        (" standby 1 authentication SECRET", f" standby 1 authentication {M}"),
        (" standby 1 authentication text SECRET", f" standby 1 authentication text {M}"),
        (" vrrp 2 authentication text SECRET", f" vrrp 2 authentication text {M}"),
        ("ntp authentication-key 1 md5 SECRET 7", f"ntp authentication-key 1 md5 {M} 7"),
        (" ip ospf authentication-key 3 SECRET", f" ip ospf authentication-key 3 {M}"),
        (" area-password SECRET", f" area-password {M}"),
        (" isis password SECRET level-1", f" isis password {M} level-1"),
        ("crypto isakmp key SECRET address 192.0.2.2", f"crypto isakmp key {M} address 192.0.2.2"),
    ],
)
def test_the_secret_of_a_line_is_masked_and_the_rest_is_kept(normalizer, line, masked):
    once = normalizer.mask(line + "\n").config

    assert once == masked + "\n"
    assert normalizer.mask(once).config == once


@pytest.mark.parametrize(
    "line",
    [
        "password encryption aes",
        "feature password encryption aes",
        "no password strength-check",
        "password strength-check",
        "snmp-server host 192.0.2.9 use-vrf management",
        "snmp-server host 192.0.2.9 source-interface mgmt0",
        "snmp-server host 192.0.2.9 version 3 priv ops",
        "snmp-server user ops network-operator",
        "tacacs-server directed-request",
        "radius-server deadtime 5",
        " standby 1 authentication md5 key-chain HSRP",
        " ip ospf authentication message-digest",
        " ip authentication key-chain eigrp 1 EIGRP",
        " authentication order dot1x mab",
        " description reset password 1234 monthly is not asked here",
        "isis network point-to-point",
        "ntp authenticate",
    ],
)
def test_a_line_without_a_secret_is_left_as_it_is(normalizer, line):
    assert normalizer.mask(line + "\n").config == line + "\n"
