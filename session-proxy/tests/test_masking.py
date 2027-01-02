import pytest
from acex_session_proxy.masking import HIDDEN, mask


class TestSecretsAreReplaced:
    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("enable secret 9 $9$abc", f"enable secret 9 {HIDDEN}"),
            ("enable secret abc", f"enable secret {HIDDEN}"),
            ("enable password 7 0822455D0A16", f"enable password 7 {HIDDEN}"),
            ("username bob privilege 15 secret 5 $1$abc$def", f"username bob privilege 15 secret 5 {HIDDEN}"),
            ("username bob password hunter2", f"username bob password {HIDDEN}"),
            ("snmp-server community topsecret RO", f"snmp-server community {HIDDEN} RO"),
            ("snmp-server community topsecret RO 10", f"snmp-server community {HIDDEN} RO 10"),
            ("set password hunter2", f"set password {HIDDEN}"),
            ("set psksecret ENC abcdef", f"set psksecret {HIDDEN} abcdef"),
            ("tacacs-server key 7 0822455D0A16", f"tacacs-server key 7 {HIDDEN}"),
            ("radius-server host 10.0.0.1 key s3cret", f"radius-server host 10.0.0.1 key {HIDDEN}"),
            (
                "snmp-server user bob grp v3 auth sha authpass priv aes 128 privpass",
                f"snmp-server user bob grp v3 auth sha {HIDDEN} priv aes 128 {HIDDEN}",
            ),
            ("ENABLE SECRET abc", f"ENABLE SECRET {HIDDEN}"),
        ],
    )
    def should_replace_the_word_that_follows(self, line, expected):
        assert mask(line) == expected

    def should_leave_an_ordinary_command_alone(self):
        for line in ["show running-config", "interface GigabitEthernet0/1", "ip route 0.0.0.0 0.0.0.0 10.0.0.1"]:
            assert mask(line) == line

    def should_leave_a_word_that_only_contains_a_secret_word_alone(self):
        assert mask("show secrets") == "show secrets"
        assert mask("description the password policy") == f"description the password {HIDDEN}"

    def should_mask_every_secret_on_a_line(self):
        assert mask("set password a ; set password b") == f"set password {HIDDEN} ; set password {HIDDEN}"

    def should_not_hold_on_to_the_secret(self):
        assert "hunter2" not in mask("username bob secret hunter2 password hunter2")
