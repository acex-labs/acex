"""What `acex node connect` needs to run `ssh` through a session: the key to ask for a certificate for, the files that
hold the certificate and the broker's host key, and the command."""

import os
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path

from acex_devkit.models.ssh_session import SshSession

from acex_cli.errors import CliError

#: The public keys looked for in ~/.ssh when none is given, a key on a security key first.
KEY_CANDIDATES = ("id_ed25519_sk.pub", "id_ecdsa_sk.pub", "id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub")


def find_public_key(given: Path | None, home: Path | None = None) -> Path:
    """The public key to get a certificate for: the one given, or the first of the usual ones in ~/.ssh."""
    if given is not None:
        path = given.expanduser()
        if path.suffix != ".pub":
            path = path.with_name(path.name + ".pub")
        if not path.is_file():
            raise CliError(f"There is no public key at {path}.")
        return path
    ssh_dir = (home or Path.home()) / ".ssh"
    for name in KEY_CANDIDATES:
        if (ssh_dir / name).is_file():
            return ssh_dir / name
    raise CliError(f"No public key found in {ssh_dir}. Give the one to use with --key.")


def split_broker(broker: str) -> tuple[str, str]:
    """The host and the port of `host:port`, also for an address in brackets."""
    host, _, port = broker.rpartition(":")
    if not host or not port.isdigit():
        raise CliError(f"The broker address {broker!r} is not host:port.")
    return host.strip("[]"), port


@dataclass(frozen=True)
class SessionFiles:
    directory: Path
    certificate: Path
    known_hosts: Path


def write_files(session: SshSession, directory: Path | None = None) -> SessionFiles:
    """The certificate and the broker's host key, in a directory only the person can read."""
    directory = directory or Path(tempfile.mkdtemp(prefix="acex-ssh-"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    host, port = split_broker(session.broker)
    entry = host if port == "22" else f"[{host}]:{port}"
    files = SessionFiles(directory, directory / "certificate.pub", directory / "known_hosts")
    for path, text in (
        (files.certificate, session.certificate.strip() + "\n"),
        (files.known_hosts, f"{entry} {session.broker_host_key.strip()}\n"),
    ):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(text)
    return files


def ssh_command(session: SshSession, public_key: Path, files: SessionFiles, target: str, user: str | None) -> list[str]:
    """`ssh` to the device through the broker. The certificate and the key are for the leg to the broker only, so the
    login on the device is left to its own settings: a security key is not asked to sign twice."""
    host, port = split_broker(session.broker)
    private = public_key.with_suffix("")
    identity = private if private.is_file() else public_key
    through_the_broker = [
        "ssh",
        "-i",
        str(identity),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        f'CertificateFile="{files.certificate}"',
        "-o",
        f'UserKnownHostsFile="{files.known_hosts}"',
        "-o",
        "StrictHostKeyChecking=yes",
        "-p",
        port,
        "-W",
        "%h:%p",
        f"{session.session_id}@{host}",
    ]
    command = ["ssh", "-o", f"ProxyCommand={shlex.join(through_the_broker)}"]
    if user:
        command += ["-l", user]
    return [*command, target]
