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

    def mask(self, raw: str) -> OpResult:
        return super().mask(self.private_key.sub(rf'\1"{MASK}"', raw))
