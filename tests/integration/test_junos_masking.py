"""
What the Junos driver masks before a configuration is stored or returned. Every value here is made up: a SECRET that is
still there after masking is a leak.
"""

import pytest
from acex_driver_juniper_junos_cli.normalizer import JuniperJunosNormalizer

M = '"<REDACTED>"'
USER = "set snmp v3 usm local-engine user ops"


@pytest.mark.parametrize(
    ("line", "masked"),
    [
        (f'{USER} privacy-aes128 privacy-key "$9$SECRET"', f"{USER} privacy-aes128 privacy-key {M}"),
        (f'{USER} privacy-aes128 privacy-password "SECRET"', f"{USER} privacy-aes128 privacy-password {M}"),
        (
            f'{USER} authentication-sha authentication-password "SECRET"',
            f"{USER} authentication-sha authentication-password {M}",
        ),
        (
            'set system archival configuration archive-sites "scp://u@192.0.2.1/x" password "$9$SECRET"',
            f'set system archival configuration archive-sites "scp://u@192.0.2.1/x" password {M}',
        ),
        (
            "set system archival configuration archive-sites scp://u@192.0.2.1/x password SECRET",
            f"set system archival configuration archive-sites scp://u@192.0.2.1/x password {M}",
        ),
        (
            'set system ntp authentication-key 1 type md5 value "SECRET"',
            f"set system ntp authentication-key 1 type md5 value {M}",
        ),
        (
            "set system login user a authentication plain-text-password-value SECRET",
            f"set system login user a authentication plain-text-password-value {M}",
        ),
        ('set snmp v3 snmp-community c community-name "SECRET"', f"set snmp v3 snmp-community c community-name {M}"),
        (
            'set protocols bgp group x authentication-key "$9$SECRET"',
            f"set protocols bgp group x authentication-key {M}",
        ),
        ('set system tacplus-server 192.0.2.1 secret "$9$SECRET"', f"set system tacplus-server 192.0.2.1 secret {M}"),
        (
            'set system root-authentication encrypted-password "$6$SECRET"',
            f"set system root-authentication encrypted-password {M}",
        ),
        # Keywords nobody listed: the form of the value is enough.
        ('set some future statement "$9$SECRET"', f"set some future statement {M}"),
        ("set some future statement $8$aes256-gcm$SECRET port 1", f"set some future statement {M} port 1"),
        ('        privacy-key "$9$SECRET"; ## SECRET-DATA', f"        privacy-key {M}; ## SECRET-DATA"),
    ],
)
def test_the_secret_of_a_line_is_masked_and_the_rest_is_kept(line, masked):
    once = JuniperJunosNormalizer().mask(line + "\n").config

    assert once == masked + "\n"
    assert JuniperJunosNormalizer().mask(once).config == once


@pytest.mark.parametrize(
    "line",
    [
        "set system login password format sha512",
        "set system services ssh root-login deny",
        'set interfaces ge-0/0/0 description "costs $9 a month"',
        "set system ntp server 192.0.2.1 key 1",
        "set system archival configuration transfer-on-commit",
    ],
)
def test_a_line_without_a_secret_is_left_as_it_is(line):
    assert JuniperJunosNormalizer().mask(line + "\n").config == line + "\n"
