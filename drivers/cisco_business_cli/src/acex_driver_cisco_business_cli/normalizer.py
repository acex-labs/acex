import re

from acex_devkit.normalizer import MASK, BaseNormalizer, OpResult, RewriteRule

# What the switch writes about the file and the hardware, not configuration anyone declared.
PREAMBLE = re.compile(
    r"^(?:config-file-header\n.*?^@|ssd-control-start\n.*?^ssd-control-end[^\n]*"
    r"|unit-type-control-start\n.*?^unit-type-control-end)\n",
    re.MULTILINE | re.DOTALL,
)


# One value, quoted when it holds spaces.
VALUE = r'(?:"[^"]*"|\S+)'
# Lines holding secrets are written with this in front, and their values encrypted. Both forms are masked.
ENCRYPTED = r"(?:encrypted )?"
# What a line says where a secret would be once it is masked.
DONE = re.escape(MASK)


def rule(name: str, pattern: str, replacement: str = rf"\1 {MASK}\2") -> RewriteRule:
    return RewriteRule(name, re.compile(pattern), replacement)


SNMP_USER = rf"^({ENCRYPTED}snmp-server user .*?\bauth\s+\S+)\s+(?!{DONE}){VALUE}"


class CiscoBusinessNormalizer(BaseNormalizer):
    # The forms of local users, the enable and line passwords, SNMP communities, trap receivers and v3 users, and
    # RADIUS and TACACS+ keys are the ones a C1300 on 4.1.3.36 writes. The NTP key rule has not been seen on one.
    # Only the first rule that matches a line is applied.
    rewrite_rules = [
        # `username a password encrypted X`, `enable password level 15 encrypted X`, ` password X encrypted`.
        rule(
            "password",
            rf"^(.*(?<![\w-])password(?:\s+level\s+\d+)?(?:\s+encrypted)?)\s+(?!encrypted\b|level\b|{DONE}){VALUE}(.*)$",
        ),
        rule("snmp_community", rf"^({ENCRYPTED}snmp-server community)\s+(?!{DONE}){VALUE}(.*)$"),
        rule(
            "snmp_host",
            rf"^({ENCRYPTED}snmp-server host \S+(?: (?:traps|informs))?"
            r"(?: version (?:1|2c))?)"
            rf"\s+(?!(?:traps|informs|version|noauth|auth|priv)\b|{DONE}){VALUE}(.*)$",
        ),
        rule("snmp_user_auth_priv", rf"{SNMP_USER}(\s+priv)\s+{VALUE}(.*)$", rf"\1 {MASK}\2 {MASK}\3"),
        rule("snmp_user_auth", rf"{SNMP_USER}(.*)$"),
        rule("server_key", rf"^({ENCRYPTED}(?:radius|tacacs)-server(?: .*?)? key)\s+(?!{DONE}){VALUE}(.*)$"),
        rule("ntp_key", rf"^({ENCRYPTED}sntp authentication-key \d+ md5)\s+(?!{DONE}){VALUE}(.*)$"),
    ]

    def normalize(self, raw: str) -> OpResult:
        return super().normalize(PREAMBLE.sub("", raw.replace("\r", "")))

    def mask(self, raw: str) -> OpResult:
        return super().mask(raw.replace("\r", ""))
