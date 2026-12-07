"""Junos normalizer for `show configuration | display set` output — vendor-specific rules only."""

import re

from acex_devkit.normalizer import BaseNormalizer, LineRule, RewriteRule

# A Junos value: a quoted string or a single token.
VALUE = r'("[^"]*"|\S+)'


class JuniperJunosNormalizer(BaseNormalizer):
    line_rules = [
        LineRule("last_commit", re.compile(r"^##\s*Last (commit|changed)")),
        LineRule("version", re.compile(r"^set version\s+")),
    ]

    rewrite_rules = [
        # `$9$` is scrambling that anyone can reverse, and `$8$` opens with the device's master password. Either is
        # masked wherever it stands, whatever the keyword before it. First, because a line is rewritten by one rule.
        RewriteRule(
            "reversible_secret",
            re.compile(r'"\$[89]\$[^"]*"|(?<!\S)\$[89]\$[^\s;"]+'),
            '"<REDACTED>"',
        ),
        # The value of an NTP key comes after its number and type: `authentication-key 1 type md5 value ...`.
        RewriteRule(
            "ntp_key_value",
            re.compile(rf"^(set system ntp authentication-key \d+ type \S+ value)\s+{VALUE}(.*)$"),
            r'\1 "<REDACTED>"\3',
        ),
        RewriteRule(
            "secret_value",
            re.compile(
                rf"^(set .*\b(?:encrypted-password|secret|authentication-key(?! \d+ type\b)|md5 \d+ key|"
                rf"pre-shared-key (?:ascii-text|hexadecimal)|authentication-password|privacy-password|"
                rf"privacy-key|plain-text-password-value|"
                rf"archive-sites \S+ password|community-name))\s+{VALUE}(.*)$"
            ),
            r'\1 "<REDACTED>"\3',
        ),
        RewriteRule(
            "snmp_community",
            re.compile(rf"^(set snmp community)\s+{VALUE}(.*)$"),
            r'\1 "<REDACTED>"\3',
        ),
    ]
