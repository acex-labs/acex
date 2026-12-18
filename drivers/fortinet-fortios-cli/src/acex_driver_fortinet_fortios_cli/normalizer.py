import re

from acex_devkit.normalizer import MASK, BaseNormalizer, LineRule, OpResult, RewriteRule

SECRET_SETTINGS = "password|passwd|psksecret|psksecret-remote|secret|auth-pwd|priv-pwd|key|md5-key"


class FortinetFortiOSNormalizer(BaseNormalizer):
    line_rules = [
        # The `#config-version=...` and `#conf_file_ver=...` header FortiOS writes ahead of the configuration.
        LineRule("header_comment", re.compile(r"^\s*#")),
    ]

    # A stored secret reads `set password ENC <blob>` and one in clear `set password <text>`. The value goes and the
    # ENC marker, which only says how the value is stored, stays. FortiOS puts ENC before every value it keeps
    # encrypted, whatever the setting is called (passwd1, sim1-pin, ppk-secret, auth-password-l1 and others), so the
    # second rule masks by the marker and the names above are only for secrets written in clear. A device encrypts the
    # same secret with a new salt each time the configuration is shown, so an ENC blob left in the text also makes
    # every read of an unchanged device a different configuration.
    rewrite_rules = [
        RewriteRule(
            "secret_setting",
            re.compile(rf"^(\s*set\s+(?:{SECRET_SETTINGS})(?:\s+ENC)?)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
        RewriteRule(
            "encrypted_setting",
            re.compile(r"^(\s*set\s+\S+\s+ENC)\s+\S+.*$"),
            rf"\1 {MASK}",
        ),
    ]

    # A private key is one quoted value that runs over many lines, so a line by line rule cannot reach it.
    private_key = re.compile(r'^(\s*set\s+private-key\s+)"[^"]*"', re.MULTILINE)

    # An SNMP community string is a password in all but name, and FortiOS shows it in clear as `set name`. Only the
    # table the line stands in says that this name is a secret. The table ends at the `end` indented as its `config`
    # line; the tables nested in it are indented further.
    community_table = re.compile(
        r"^([ \t]*)config (?:system snmp community|switch-controller snmp-community|snmp-community|community)\s*$"
        r".*?^\1end\s*$",
        re.MULTILINE | re.DOTALL,
    )
    community_name = re.compile(r"^([ \t]*set name )\S.*$", re.MULTILINE)

    def mask(self, raw: str) -> OpResult:
        raw = self.private_key.sub(rf'\1"{MASK}"', raw)
        raw = self.community_table.sub(lambda table: self.community_name.sub(rf'\1"{MASK}"', table.group()), raw)
        return super().mask(raw)
