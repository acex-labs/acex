"""Replace the secrets in a line a person typed before it leaves the proxy.

This is a rule, not a guarantee: it knows the commands that carry a secret on the line itself (a password, an enable
secret, a community string, a pre-shared key) and replaces the word that follows. A secret that a command reads from a
prompt that does not echo is never stored at all (see `recorder`), and a secret in a form this does not know is stored.
"""

import re

HIDDEN = "<REDACTED>"

_SECRET_WORDS = (
    r"password|passwd|secret|passphrase|psk|psksecret|pre-shared-key|community|auth-password|priv-password|"
    r"key-string|shared-secret"
)

# `enable secret 9 abc`, `username bob privilege 15 secret 5 abc`, `snmp-server community abc ro`, FortiOS
# `set password abc`, `set psksecret abc`: the word that names a secret, an optional encryption type, then the secret.
_AFTER_A_SECRET_WORD = re.compile(rf"(?i)\b((?:{_SECRET_WORDS})(?:\s+\d{{1,2}})?)\s+(\S+)")
# `snmp-server user bob grp v3 auth sha abc priv aes 128 abc`
_SNMP_V3 = re.compile(r"(?i)\b(auth\s+(?:md5|sha\w*)|priv\s+(?:aes|des|3des)\w*(?:\s+\d+)?)\s+(\S+)")
# `tacacs-server key abc`, `radius-server host 10.0.0.1 key 7 abc`, `tacacs server X ... key abc`
_SERVER_KEY = re.compile(r"(?i)\b((?:tacacs|radius)[\w-]*\s+[^\n]*?\bkey(?:\s+\d)?)\s+(\S+)")


def mask(line: str) -> str:
    """The line with the secrets it holds replaced by `<REDACTED>`."""
    for pattern in (_SERVER_KEY, _SNMP_V3, _AFTER_A_SECRET_WORD):
        line = pattern.sub(lambda match: f"{match.group(1)} {HIDDEN}", line)
    return line
