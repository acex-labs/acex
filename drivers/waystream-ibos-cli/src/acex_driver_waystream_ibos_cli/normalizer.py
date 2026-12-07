import re

from acex_devkit.normalizer import MASK, BaseNormalizer, OpResult, RewriteRule

# Added at run time by scripts and DHCP snooping, not configuration anyone declared.
VOLATILE = re.compile(r"^[ \t]*!volatile\b[^\n]*\n?", re.MULTILINE)
# What a line says where a secret would be once it is masked.
DONE = re.escape(MASK)


def rule(name: str, before: str) -> RewriteRule:
    """The word after `before` is a secret."""
    return RewriteRule(name, re.compile(rf"^({before})\s+(?!{DONE})(?:\"[^\"]*\"|\S+)(.*)$"), rf"\1 {MASK}\2")


class WaystreamIBOSNormalizer(BaseNormalizer):
    # The syntax is the one of the iBOS 7.5.2 command reference. `username X password Y encrypted` has been seen on
    # a switch. Only the first rule that matches a line is applied.
    rewrite_rules = [
        rule("username_password", r"username\s+\S+\s+(?:role\s+li\s+)?password"),
        rule("enable_secret", r"enable secret"),
        rule("console_password", r"console password"),
        rule("notify_community", r"[ \t]*notify\s+\S+\s+community"),
        rule("notify_user_password", r"[ \t]*notify\s+\S+\s+user\s+\S+\s+password"),
        rule("snmp_community", r"[ \t]*community"),
        rule("snmp_user_password", r"[ \t]*snmp-user\s+\S+\s+password"),
        rule("radius_secret", r"radius\s+server\s+\S+\s+secret"),
        rule("tacacs_secret", r"tacacs-plus\s+(?:seq\s+\d+\s+)?server\s+\S+\s+secret"),
        rule("license_key", r"license\s+\S+"),
        # A safety net behind the rules above, for syntax not seen anywhere: it errs towards masking too much.
        rule("other_secret", r".*?\s(?:password|secret|key)"),
    ]

    def normalize(self, raw: str) -> OpResult:
        return super().normalize(VOLATILE.sub("", raw.replace("\r", "")))

    def mask(self, raw: str) -> OpResult:
        return super().mask(raw.replace("\r", ""))
