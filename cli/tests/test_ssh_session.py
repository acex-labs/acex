"""`acex node connect`: ask ACEX for a session, then run ssh through the broker with the certificate."""

import base64
import shlex
import shutil
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from acex_cli import ssh_session
from acex_cli.commands import node
from acex_cli.errors import CliError, explain
from acex_client import AcexAuthError
from acex_client.exceptions import (
    AcexConflictError,
    AcexHTTPError,
    AcexKeyLoginRequired,
    AcexNotFoundError,
    AcexServerError,
)
from acex_devkit.models.ssh_session import SshSession
from typer.testing import CliRunner

runner = CliRunner()
KEY = "sk-ssh-ed25519@openssh.com " + base64.b64encode(b"a key").decode() + " alice@laptop"


def session(**changes) -> SshSession:
    values = {
        "session_id": "a" * 32,
        "agent_id": "site-a",
        "broker": "broker.example:2222",
        "broker_host_key": "ssh-ed25519 AAAAbroker",
        "certificate": "sk-ssh-ed25519-cert-v01@openssh.com AAAAcert",
        "expires_at": datetime.now(UTC) + timedelta(minutes=10),
        **changes,
    }
    return SshSession(**values)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".ssh").mkdir()
    return tmp_path


class TestTheKey:
    def test_is_the_one_given_with_or_without_the_ending(self, tmp_path):
        key = tmp_path / "mine.pub"
        key.write_text(KEY)
        assert ssh_session.find_public_key(tmp_path / "mine.pub") == key
        assert ssh_session.find_public_key(tmp_path / "mine") == key

    def test_is_a_key_on_a_security_key_before_the_others(self, home):
        for name in ("id_rsa.pub", "id_ed25519.pub", "id_ed25519_sk.pub"):
            (home / ".ssh" / name).write_text(KEY)
        assert ssh_session.find_public_key(None).name == "id_ed25519_sk.pub"

    def test_says_where_it_looked_and_how_to_name_one(self, home):
        with pytest.raises(CliError, match="--key"):
            ssh_session.find_public_key(None)

    def test_says_when_the_given_key_is_not_there(self, tmp_path):
        with pytest.raises(CliError, match="no public key"):
            ssh_session.find_public_key(tmp_path / "missing.pub")


class TestTheFiles:
    def test_hold_the_certificate_and_the_host_key_of_the_broker_and_only_the_person_reads_them(self, tmp_path):
        files = ssh_session.write_files(session(), tmp_path / "s")
        assert files.certificate.read_text() == "sk-ssh-ed25519-cert-v01@openssh.com AAAAcert\n"
        assert files.known_hosts.read_text() == "[broker.example]:2222 ssh-ed25519 AAAAbroker\n"
        for path in (files.directory, files.certificate, files.known_hosts):
            assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0

    def test_name_the_broker_without_brackets_on_the_port_of_ssh(self, tmp_path):
        files = ssh_session.write_files(session(broker="broker.example:22"), tmp_path / "s")
        assert files.known_hosts.read_text().startswith("broker.example ssh-ed25519")

    @pytest.mark.parametrize("broker", ["broker.example", "broker.example:port", ":2222"])
    def test_refuse_a_broker_that_is_not_host_and_port(self, tmp_path, broker):
        with pytest.raises(CliError, match="not host:port"):
            ssh_session.write_files(session(broker=broker), tmp_path / "s")


class TestTheCommand:
    def command(self, tmp_path, **kwargs):
        public = tmp_path / "id_ed25519_sk.pub"
        public.write_text(KEY)
        files = ssh_session.write_files(session(), tmp_path / "s")
        return shlex.split(
            shlex.join(ssh_session.ssh_command(session(), public, files, "10.1.2.3", kwargs.get("user")))
        ), files

    def test_runs_ssh_to_the_device_through_the_broker_as_the_session(self, tmp_path):
        command, files = self.command(tmp_path)
        assert command[:2] == ["ssh", "-o"]
        assert command[-1] == "10.1.2.3"
        proxy = shlex.split(command[2].removeprefix("ProxyCommand="))
        assert proxy[0] == "ssh"
        assert proxy[-1] == "a" * 32 + "@broker.example"
        assert proxy[proxy.index("-p") + 1] == "2222"
        assert proxy[proxy.index("-W") + 1] == "[%h]:%p"
        assert f'CertificateFile="{files.certificate}"' in proxy
        assert f'UserKnownHostsFile="{files.known_hosts}"' in proxy
        assert "StrictHostKeyChecking=yes" in proxy
        assert "IdentitiesOnly=yes" in proxy

    def test_keeps_the_certificate_and_the_key_to_the_leg_to_the_broker(self, tmp_path):
        command, _ = self.command(tmp_path)
        outside = [part for part in command if not part.startswith("ProxyCommand=")]
        assert not any("Certificate" in part or part == "-i" for part in outside)

    def test_uses_the_private_key_next_to_the_public_one_when_there_is_one(self, tmp_path):
        (tmp_path / "id_ed25519_sk").write_text("handle")
        command, _ = self.command(tmp_path)
        proxy = shlex.split(command[2].removeprefix("ProxyCommand="))
        assert proxy[proxy.index("-i") + 1] == str(tmp_path / "id_ed25519_sk")

    def test_leaves_it_to_the_agent_when_the_private_key_is_not_a_file(self, tmp_path):
        command, _ = self.command(tmp_path)
        proxy = shlex.split(command[2].removeprefix("ProxyCommand="))
        assert proxy[proxy.index("-i") + 1] == str(tmp_path / "id_ed25519_sk.pub")

    def test_logs_in_as_the_user_asked_for(self, tmp_path):
        command, _ = self.command(tmp_path, user="admin")
        assert command[-4:] == ["-l", "admin", "--", "10.1.2.3"]


def _connection(ip="10.1.2.3", connection_type="ssh"):
    return SimpleNamespace(target_ip=ip, primary=True, connection_type=connection_type)


def _node():
    return SimpleNamespace(
        id=7,
        logical_node=SimpleNamespace(hostname="core-1", site="hq"),
        management_connections=[_connection()],
    )


@pytest.fixture
def sdk(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(node, "get_sdk", lambda context: fake)
    fake.inventory.node_instances.get.return_value = _node()
    return fake


def invoke(*args):
    return runner.invoke(node.app, ["connect", *args], obj=MagicMock())


class TestTheCommandLine:
    def test_opens_a_session_for_the_key_and_runs_ssh_through_the_broker(self, sdk, home, monkeypatch):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY + "\n")
        sdk.inventory.node_instances.open_ssh_session.return_value = session()
        ran = MagicMock(return_value=SimpleNamespace(returncode=0))
        monkeypatch.setattr(node.subprocess, "run", ran)

        result = invoke("7")

        assert result.exit_code == 0, result.output
        sdk.inventory.node_instances.open_ssh_session.assert_called_once_with(7, KEY, mode="auto")
        [(command,), _] = ran.call_args
        assert command[-1] == "10.1.2.3"
        assert "a" * 32 in result.output
        assert "site-a" in result.output

    def test_passes_on_the_exit_code_of_ssh_and_removes_what_it_wrote(self, sdk, home, monkeypatch):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY)
        sdk.inventory.node_instances.open_ssh_session.return_value = session()
        written = []

        def run(command, check):
            proxy = shlex.split(command[2].removeprefix("ProxyCommand="))
            certificate = next(part for part in proxy if part.startswith("CertificateFile="))
            written.append(Path(certificate.removeprefix("CertificateFile=").strip('"')))
            assert written[0].is_file()
            return SimpleNamespace(returncode=255)

        monkeypatch.setattr(node.subprocess, "run", run)
        result = invoke("7")

        assert result.exit_code == 255
        assert not written[0].exists()
        assert not written[0].parent.exists()

    def test_prints_the_command_and_keeps_the_files_when_asked(self, sdk, home, monkeypatch):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY)
        sdk.inventory.node_instances.open_ssh_session.return_value = session()
        ran = MagicMock()
        monkeypatch.setattr(node.subprocess, "run", ran)

        result = invoke("7", "--show-command")

        assert result.exit_code == 0
        ran.assert_not_called()
        directory = home / ".acex" / "sessions" / ("a" * 32)
        assert (directory / "certificate.pub").is_file()
        assert str(directory / "known_hosts") in result.output
        assert "ProxyCommand=" in result.output

    def test_says_to_use_direct_when_the_site_has_no_agent(self, sdk, home):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY)
        sdk.inventory.node_instances.open_ssh_session.side_effect = AcexConflictError(
            409, '{"detail": "The site hq names no agent for SSH sessions"}'
        )
        result = invoke("7")
        assert result.exit_code != 0
        assert isinstance(result.exception, CliError)
        assert "names no agent" in str(result.exception)
        assert "--direct" in str(result.exception)

    def test_asks_for_a_key_before_it_asks_acex_when_there_is_none(self, sdk, home):
        result = invoke("7")
        assert isinstance(result.exception, CliError)
        sdk.inventory.node_instances.open_ssh_session.assert_not_called()

    def test_connects_straight_from_this_computer_with_direct(self, sdk, monkeypatch):
        execvp = MagicMock()
        monkeypatch.setattr(node.os, "execvp", execvp)
        invoke("7", "--direct", "--user", "admin")
        execvp.assert_called_once_with("ssh", ["ssh", "-l", "admin", "--", "10.1.2.3"])
        sdk.inventory.node_instances.open_ssh_session.assert_not_called()

    @pytest.mark.parametrize(
        "error",
        [
            AcexNotFoundError(404, '{"detail": "Not Found"}'),
            AcexHTTPError(405, '{"detail": "Method Not Allowed"}'),
            AcexServerError(503, '{"detail": "SSH sessions are not set up on this installation"}'),
        ],
    )
    def test_says_to_use_direct_when_the_api_has_no_sessions_to_give(self, sdk, home, error):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY)
        sdk.inventory.node_instances.open_ssh_session.side_effect = error
        result = invoke("7")
        assert isinstance(result.exception, CliError)
        assert "--direct" in str(result.exception)

    def test_does_not_say_to_use_direct_for_an_error_that_direct_does_not_help(self, sdk, home):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY)
        sdk.inventory.node_instances.open_ssh_session.side_effect = AcexHTTPError(403, '{"detail": "no"}')
        result = invoke("7")
        assert isinstance(result.exception, AcexHTTPError)

    def test_says_to_use_direct_when_there_is_no_key_to_ask_for_a_certificate_for(self, sdk, home):
        result = invoke("7")
        assert "--direct" in str(result.exception)

    @pytest.mark.parametrize("session_id", ["../../.ssh", "..", "a/b", "", "a" * 65, "a b", "a\nb"])
    def test_does_not_follow_a_session_id_that_is_a_path(self, sdk, home, monkeypatch, session_id):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY)
        sdk.inventory.node_instances.open_ssh_session.return_value = SimpleNamespace(
            **{**session().__dict__, "session_id": session_id, "mode": "tunnel"}
        )
        ran = MagicMock()
        monkeypatch.setattr(node.subprocess, "run", ran)

        result = invoke("7", "--show-command")

        assert isinstance(result.exception, CliError)
        ran.assert_not_called()
        assert not (home / ".acex").exists()
        assert not (home / ".ssh" / "known_hosts").exists()


class TestWhatTheApiAnswersIsNotTrusted:
    @pytest.mark.parametrize("target", ["10.1.2.3", "fd00::5", "192.168.0.1"])
    def test_takes_a_plain_address_for_the_destination(self, target):
        assert ssh_session.check_target(target) == target

    @pytest.mark.parametrize(
        "target", ["-oProxyCommand=touch /tmp/x", "fd00::1%eth0", "fd00::1%$(id)", "10.1.2.3 -v", "host.example", ""]
    )
    def test_refuses_anything_else_as_the_destination(self, target, tmp_path):
        with pytest.raises(CliError, match="not an IP address|names an interface"):
            ssh_session.check_target(target)
        public = tmp_path / "id_ed25519_sk.pub"
        public.write_text(KEY)
        files = ssh_session.write_files(session(), tmp_path / "s")
        with pytest.raises(CliError):
            ssh_session.ssh_command(session(), public, files, target, None)

    def test_ends_the_options_before_the_destination(self, tmp_path):
        public = tmp_path / "id_ed25519_sk.pub"
        public.write_text(KEY)
        files = ssh_session.write_files(session(), tmp_path / "s")
        assert ssh_session.ssh_command(session(), public, files, "10.1.2.3", None)[-2:] == ["--", "10.1.2.3"]
        files = ssh_session.write_files(proxied(), tmp_path / "p")
        assert ssh_session.ssh_command(proxied(), public, files, "10.1.2.3", None)[-2:] == [
            "--",
            "a" * 32 + "@session-proxy",
        ]

    @pytest.mark.parametrize("session_id", ["../../.ssh", "..", "a/b", "", "a" * 65])
    def test_writes_nothing_for_a_session_id_that_is_a_path(self, tmp_path, session_id):
        with pytest.raises(CliError, match="session id"):
            ssh_session.write_files(session(session_id=session_id), tmp_path / "s")
        assert not (tmp_path / "s").exists()

    @pytest.mark.parametrize(
        "changes",
        [
            {"broker_host_key": "ssh-ed25519 AAAAbroker\nevil.example ssh-ed25519 AAAAevil"},
            {"certificate": "sk-ssh-ed25519-cert-v01@openssh.com AAAAcert\nmore"},
            {"broker": "broker.example:2222\r\nevil.example:22"},
        ],
    )
    def test_refuses_a_broker_host_key_or_certificate_of_more_than_one_line(self, tmp_path, changes):
        with pytest.raises(CliError, match="more than one line"):
            ssh_session.write_files(session(**changes), tmp_path / "s")

    @pytest.mark.skipif(shutil.which("ssh") is None, reason="needs the OpenSSH client")
    @pytest.mark.parametrize("target", ["10.1.2.3", "fd00::5"])
    def test_gives_the_hop_an_address_and_a_port_that_ssh_can_read_whatever_the_family(self, tmp_path, target):
        """`-W fd00::5:22` is refused by ssh itself as a forwarding that is neither: ask the OpenSSH on this computer
        what the hop runs for the address (ssh leaves `%h` and `%p` for the run), and whether it reads it."""
        public = tmp_path / "id_ed25519_sk.pub"
        public.write_text(KEY)
        files = ssh_session.write_files(session(), tmp_path / "s")
        command = ssh_session.ssh_command(session(), public, files, target, None)
        ran = subprocess.run(
            ["ssh", "-G", "-F", "/dev/null", *command[1:]], capture_output=True, text=True, timeout=60, check=False
        )
        assert ran.returncode == 0, ran.stderr
        hop = shlex.split(
            next(line for line in ran.stdout.splitlines() if line.startswith("proxycommand ")).split(" ", 1)[1]
        )
        forwarding = hop[hop.index("-W") + 1].replace("%h", target).replace("%p", "22")
        parsed = subprocess.run(
            ["ssh", "-F", "/dev/null", "-o", "ProxyCommand=false", "-W", forwarding, "user@host"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert "Bad stdio forwarding specification" not in parsed.stderr, (forwarding, parsed.stderr)


class TestTheMessages:
    def test_says_a_key_login_that_did_not_come_through_is_not_the_same_as_not_logged_in(self):
        step = AcexKeyLoginRequired(
            401, '{"detail": "the key login is too old"}', "http://keys/realms/keys", "ssh-key-login", 300
        )
        text = explain(step)
        assert "security key" in text
        assert "too old" in text
        assert explain(AcexAuthError(401, "")) != text


def proxied(**changes) -> SshSession:
    return session(mode="proxy", proxy_host_key="ssh-ed25519 AAAAproxy", **changes)


class TestASessionThroughTheProxy:
    def command(self, tmp_path):
        public = tmp_path / "id_ed25519_sk.pub"
        public.write_text(KEY)
        files = ssh_session.write_files(proxied(), tmp_path / "s")
        return ssh_session.ssh_command(proxied(), public, files, "10.1.2.3", "admin"), files

    def test_pins_the_host_key_of_the_proxy_next_to_the_one_of_the_broker(self, tmp_path):
        files = ssh_session.write_files(proxied(), tmp_path / "s")
        assert files.known_hosts.read_text().splitlines() == [
            "[broker.example]:2222 ssh-ed25519 AAAAbroker",
            "session-proxy ssh-ed25519 AAAAproxy",
        ]

    def test_refuses_a_session_without_the_host_key_of_the_proxy(self, tmp_path):
        with pytest.raises(CliError, match="host key of the session proxy"):
            ssh_session.write_files(session(mode="proxy"), tmp_path / "s")

    def test_runs_ssh_to_the_proxy_through_the_broker_with_a_proxy_command_of_its_own(self, tmp_path):
        command, files = self.command(tmp_path)
        assert "-J" not in command
        assert command[-1] == "a" * 32 + "@session-proxy"
        hop = shlex.split(
            next(word for word in command if word.startswith("ProxyCommand=")).removeprefix("ProxyCommand=")
        )
        assert hop[-3:] == ["-W", "[%h]:%p", "a" * 32 + "@broker.example"]
        assert hop[hop.index("-p") + 1] == "2222"
        assert f'CertificateFile="{files.certificate}"' in hop
        assert f'UserKnownHostsFile="{files.known_hosts}"' in hop
        assert "IdentitiesOnly=yes" in hop
        assert "StrictHostKeyChecking=yes" in hop

    def test_gives_the_person_s_key_and_certificate_to_the_hop_to_the_broker_only(self, tmp_path):
        command, files = self.command(tmp_path)
        assert "-i" not in command
        assert not [word for word in command if word.startswith("CertificateFile")]
        assert f'UserKnownHostsFile="{files.known_hosts}"' in command
        assert "StrictHostKeyChecking=yes" in command

    @pytest.mark.skipif(shutil.which("ssh") is None, reason="needs the OpenSSH client")
    def test_gives_what_ssh_runs_for_the_broker_the_certificate_and_the_pinned_host_key(self, tmp_path):
        """What the command line sets goes to the destination, so it is asked of the OpenSSH on this computer (`ssh -G`
        connects to nothing) what the destination gets and what it runs for the hop to the broker."""
        public = tmp_path / "id_ed25519_sk.pub"
        public.write_text(KEY)
        files = ssh_session.write_files(proxied(), tmp_path / "s")
        command = ssh_session.ssh_command(proxied(), public, files, "10.1.2.3", None)

        ran = subprocess.run(
            ["ssh", "-G", "-F", "/dev/null", *command[1:]], capture_output=True, text=True, timeout=60, check=False
        )

        assert ran.returncode == 0, ran.stderr
        config = {}
        for line in ran.stdout.splitlines():
            key, _, value = line.partition(" ")
            config.setdefault(key, []).append(value)
        [hop] = config["proxycommand"]
        assert str(files.certificate) in hop, "the hop to the broker is started without the certificate"
        assert str(files.known_hosts) in hop, "the hop to the broker does not use the pinned host key"
        assert "broker.example" in hop
        assert str(files.certificate) not in config.get("certificatefile", [])
        assert not [path for path in config["identityfile"] if str(tmp_path) in path], "the proxy is offered the key"
        assert [config["hostname"], config["user"]] == [["session-proxy"], ["a" * 32]]
        assert str(files.known_hosts) in config["userknownhostsfile"][0]
        assert config["stricthostkeychecking"] == ["true"]

    def test_does_not_ask_ssh_to_log_in_as_a_user_on_the_device(self, tmp_path):
        command, _ = self.command(tmp_path)
        assert "-l" not in command
        assert "10.1.2.3" not in command

    def test_says_so_and_runs_the_command(self, sdk, home, monkeypatch):
        (home / ".ssh" / "id_ed25519_sk.pub").write_text(KEY)
        sdk.inventory.node_instances.open_ssh_session.return_value = proxied()
        ran = MagicMock(return_value=SimpleNamespace(returncode=0))
        monkeypatch.setattr(node.subprocess, "run", ran)

        result = invoke("7", "--mode", "proxy", "--user", "admin")

        assert result.exit_code == 0, result.output
        sdk.inventory.node_instances.open_ssh_session.assert_called_once_with(7, KEY, mode="proxy")
        assert "session proxy" in result.output
        assert "--user is not used" in result.output
        [(command,), _] = ran.call_args
        assert command[-1] == "a" * 32 + "@session-proxy"
        assert any(word.startswith("ProxyCommand=") for word in command)

    def test_refuses_a_mode_it_does_not_know(self, sdk, home):
        result = invoke("7", "--mode", "fast")
        assert isinstance(result.exception, CliError)
        sdk.inventory.node_instances.open_ssh_session.assert_not_called()
