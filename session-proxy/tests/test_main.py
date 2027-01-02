import os
import stat

import asyncssh
from acex_session_proxy.main import StartupError, host_key_command, read_host_key


class TestTheHostKey:
    def should_make_a_key_and_print_its_public_half(self, tmp_path, capsys):
        path = tmp_path / "host_key"
        assert host_key_command(str(path)) == 0
        printed = capsys.readouterr().out.strip()
        assert printed.startswith("ssh-ed25519 ")
        assert " " in printed and "\n" not in printed
        assert asyncssh.read_private_key(path).export_public_key().decode().strip() == printed

    def should_keep_the_private_key_to_its_owner(self, tmp_path):
        path = tmp_path / "host_key"
        host_key_command(str(path))
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    def should_not_change_a_key_that_exists(self, tmp_path, capsys):
        path = tmp_path / "host_key"
        host_key_command(str(path))
        first = capsys.readouterr().out
        host_key_command(str(path))
        assert capsys.readouterr().out == first

    def should_say_where_to_put_it_when_it_is_not_said(self, capsys):
        assert host_key_command(None) == 2

    def should_read_the_key_it_made(self, tmp_path):
        path = tmp_path / "host_key"
        host_key_command(str(path))
        assert read_host_key(str(path)).get_algorithm() == "ssh-ed25519"

    def should_explain_when_the_key_is_missing(self, tmp_path):
        try:
            read_host_key(str(tmp_path / "nope"))
        except StartupError as error:
            assert "host-key" in str(error)
        else:
            raise AssertionError("it did not explain")

    def should_explain_when_no_key_is_set(self):
        try:
            read_host_key(None)
        except StartupError as error:
            assert "HOST_KEY_FILE" in str(error)
        else:
            raise AssertionError("it did not explain")
