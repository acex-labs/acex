"""Cisco IOS / IOS-XE normalizer — vendor-specific rules only."""

import re

from acex_devkit.normalizer import MASK, BaseNormalizer, BlockRule, LineRule, RewriteRule

# The privacy key that can follow the authentication key of an SNMPv3 user.
_PRIV = r"(\s+priv(?:\s+(?:des|3des|aes-128|aes(?:\s+(?:128|192|256))?))?)\s+(\"[^\"]*\"|\S+)"


def secret(name: str, prefix: str, after: str = "") -> RewriteRule:
    """Mask the value that follows `prefix`, past the digit that says how it is stored. `after` is a second keyword
    on the same line with a value of its own: a line is rewritten by one rule only."""
    pattern = prefix + rf"(?!\s+(?:\d\s+)?{re.escape(MASK)}(?:\s|$))" + r"((?:\s+\d(?=\s+\S))?)\s+(\"[^\"]*\"|\S+)"
    replacement = rf"\1\2 {MASK}"
    if after:
        pattern += after
        replacement += rf"\4 {MASK}"
    return RewriteRule(name, re.compile(pattern + r"(.*)$"), replacement + (r"\6" if after else r"\4"))


class CiscoIOSXENormalizer(BaseNormalizer):
    line_rules = [
        LineRule("header_building", re.compile(r"^Building configuration\.\.\.")),
        LineRule("header_current", re.compile(r"^Current configuration\s*:\s*\d+\s*bytes")),
        LineRule("last_change", re.compile(r"^!\s*Last configuration change")),
        LineRule("nvram_updated", re.compile(r"^!\s*NVRAM config last updated")),
        LineRule("no_change", re.compile(r"^!\s*No configuration change")),
        # NX-OS stamps the time of the command on every `show running-config`.
        LineRule("nxos_time", re.compile(r"^!Time:")),
        LineRule("ntp_clock_period", re.compile(r"^\s*ntp clock-period\s+\d+")),
        LineRule("license_udi", re.compile(r"^\s*license udi\s+")),
        LineRule("license_boot", re.compile(r"^\s*license boot level\s+")),
        LineRule("snmp_engineid", re.compile(r"^\s*snmp-server engineID\s+")),
        LineRule("cts_sxp_dynamic", re.compile(r"^\s*cts sxp connection peer\s+")),
        LineRule("end_marker", re.compile(r"^end\s*$")),
        LineRule("version_banner", re.compile(r"^version\s+\d+\.\d+\s*$")),
        LineRule("boot_marker", re.compile(r"^\s*boot-start-marker\s*$")),
        LineRule("boot_end_marker", re.compile(r"^\s*boot-end-marker\s*$")),
    ]

    block_rules = [
        BlockRule("pki_cert_chain", re.compile(r"^crypto pki certificate chain\s+")),
        BlockRule("pki_trustpoint_self", re.compile(r"^crypto pki trustpoint\s+TP-self-signed-")),
        BlockRule("pki_certificate_self", re.compile(r"^crypto pki certificate\s+self-signed")),
    ]

    rewrite_rules = [
        RewriteRule(
            "enable_secret",
            re.compile(r"^(\s*enable secret\s+\d+)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        RewriteRule(
            "enable_password",
            re.compile(r"^(\s*enable password(?:\s+\d+)?)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        RewriteRule(
            "username_secret",
            re.compile(r"^(\s*username\s+\S+(?:\s+privilege\s+\d+)?\s+secret\s+\d+)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        RewriteRule(
            "username_password",
            re.compile(r"^(\s*username\s+\S+(?:\s+privilege\s+\d+)?\s+password(?:\s+\d+)?)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        RewriteRule(
            "snmp_community",
            re.compile(r"^(\s*snmp-server community)\s+\S+(\s+.*)?$"),
            rf"\1 {MASK}\2",
        ),
        RewriteRule(
            "aaa_shared_key",
            re.compile(r"^(\s*key(?:\s+\d+)?)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        RewriteRule(
            "ike_psk",
            re.compile(r"^(\s*pre-shared-key(?:\s+address\s+\S+)?)\s+key\s+\S+.*$"),
            rf"\1 key {MASK}",
        ),
        RewriteRule(
            "ospf_md5_key",
            re.compile(r"^(\s*ip ospf message-digest-key\s+\d+\s+md5(?:\s+\d+)?)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        RewriteRule(
            "bgp_password",
            re.compile(r"^(\s*neighbor\s+\S+\s+password(?:\s+\d+)?)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        # The lines below hold a secret after a keyword; the rest of the line is kept.
        secret("snmp_user_auth_priv", r"^(\s*snmp-server user\s+.*?\sauth\s+\S+)", after=_PRIV),
        secret("snmp_user_auth", r"^(\s*snmp-server user\s+.*?\sauth\s+\S+)"),
        secret("snmp_host_community", r"^(\s*snmp-server host\s+\S+.*?\sversion\s+(?:1|2c))"),
        secret(
            "snmp_host_community_v1",
            r"^(\s*snmp-server host\s+\S+(?:\s+vrf\s+\S+)?(?:\s+(?:traps|informs))?)"
            r"(?!\s+(?:version|vrf|use-vrf|source-interface|source|filter-vrf|udp-port|traps|informs)\b)",
        ),
        secret("aaa_server_key", r"^(\s*(?:tacacs|radius)-server\b.*?\skey)"),
        secret("coa_server_key", r"^(.*?\bserver-key)"),
        secret("key_string", r"^(.*?\bkey-string)"),
        secret("line_password", r"^(\s*password)(?!\s+(?:encryption|strength-check|prompt)\b)"),
        secret("typed_password", r"^(.*?\spassword)(?=\s+\d\s+\S)"),
        secret("ntp_authentication_key", r"^(\s*ntp authentication-key\s+\d+\s+\S+)"),
        secret("ospf_authentication_key", r"^(\s*(?:ipv?6? ospf )?authentication-key)"),
        secret("fhrp_text", r"^(\s*(?:(?:standby|vrrp|glbp)\s+(?:\d+\s+)?)?authentication\s+text)"),
        secret("hsrp_plain", r"^(\s*standby\s+(?:\d+\s+)?authentication)(?!\s+(?:md5|text)\b)"),
        secret("isis_password", r"^(\s*(?:isis\s+password|area-password|domain-password))"),
        secret("isakmp_key", r"^(\s*crypto isakmp key)"),
    ]
