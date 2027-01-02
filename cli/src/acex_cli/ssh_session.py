"""What `acex node connect` needs to run `ssh` through a session: the key to ask for a certificate for, the files that
hold the certificate and the host keys, and the command."""

import ipaddress
import os
import re
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path

from acex_devkit.models.ssh_session import SshSession

from acex_cli.errors import CliError

#: What the inner hop of a session through the proxy asks for as its host. The broker does not read it, and the proxy
#: is known by its host key: this is the name that key is stored under in the known hosts file.
PROXY_HOST = "session-proxy"

#: What a session id looks like: ACEX makes it of hexadecimal digits. It becomes a directory name and the user name of
#: the `ssh` command, so it is checked and not taken as it comes.
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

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
    raise CliError(
        f"No public key found in {ssh_dir}. Give the one to use with --key, or connect straight from this computer "
        "with --direct."
    )


def check_session_id(session_id: str) -> str:
    """The session id, if it is one. An answer with another (`../../.ssh`) is not followed to where that leads."""
    if not SESSION_ID.fullmatch(session_id):
        raise CliError("ACEX answered with a session id that is not one, so the session is not used.")
    return session_id


def check_target(target: str) -> str:
    """The address of the device as the `ssh` command is to be given it: a plain IP address, as ACEX checks it, and not
    an option, a name with a zone or anything else that the command line would read as more than an address."""
    try:
        address = ipaddress.ip_address(target)
    except ValueError as error:
        raise CliError(f"The management address {target!r} of the node is not an IP address.") from error
    if getattr(address, "scope_id", None):
        raise CliError(f"The management address {target!r} of the node names an interface.")
    return target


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
    """The certificate and the host keys of the broker and, for a session through the proxy, of the proxy, in a
    directory only the person can read."""
    check_session_id(session.session_id)
    for text in (session.broker, session.broker_host_key, session.proxy_host_key or "", session.certificate):
        if "\n" in text.strip() or "\r" in text:
            raise CliError("ACEX answered with a broker, a host key or a certificate of more than one line.")
    directory = directory or Path(tempfile.mkdtemp(prefix="acex-ssh-"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    host, port = split_broker(session.broker)
    entry = host if port == "22" else f"[{host}]:{port}"
    known_hosts = f"{entry} {session.broker_host_key.strip()}\n"
    if session.mode == "proxy":
        if not session.proxy_host_key:
            raise CliError("ACEX did not give the host key of the session proxy, so it cannot be checked.")
        known_hosts += f"{PROXY_HOST} {session.proxy_host_key.strip()}\n"
    files = SessionFiles(directory, directory / "certificate.pub", directory / "known_hosts")
    for path, text in (
        (files.certificate, session.certificate.strip() + "\n"),
        (files.known_hosts, known_hosts),
    ):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(text)
    return files


def _identity(public_key: Path) -> Path:
    private = public_key.with_suffix("")
    return private if private.is_file() else public_key


def _hop_to_the_broker(session: SshSession, public_key: Path, files: SessionFiles) -> list[str]:
    """`ssh` to the broker that forwards its standard input and output to the host and the port it is given (`%h` and
    `%p` of the `ssh` that runs it as its ProxyCommand). The address is in brackets, as `-W` reads `fd00::5:22` as
    neither an address nor a port. The certificate, the key and the pinned host key of the broker are for this hop
    only, and are given to it here, in its own command line."""
    host, port = split_broker(session.broker)
    return [
        "ssh",
        "-i",
        str(_identity(public_key)),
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
        "[%h]:%p",
        f"{session.session_id}@{host}",
    ]


def ssh_command(session: SshSession, public_key: Path, files: SessionFiles, target: str, user: str | None) -> list[str]:
    """`ssh` to the device through the broker, or for a session through the proxy to the proxy, which logs in to the
    device itself. In both the certificate and the key are for the leg to the broker only."""
    if session.mode == "proxy":
        return proxy_command(session, public_key, files)
    command = ["ssh", "-o", f"ProxyCommand={shlex.join(_hop_to_the_broker(session, public_key, files))}"]
    if user:
        command += ["-l", user]
    return [*command, "--", check_target(target)]


def proxy_command(session: SshSession, public_key: Path, files: SessionFiles) -> list[str]:
    """`ssh` to the session proxy, through the broker. The person's ssh session runs inside the channel that the broker
    opens to the proxy, so the proxy, and not the device, is where it ends. The hop to the broker is a ProxyCommand of
    its own, as in a tunnel, and not a jump host (`-J`): OpenSSH gives what is set on the command line to the
    destination and starts a jump host with none of it, so the certificate would go to the proxy and the host key that
    ACEX handed out for the broker would not be the one that is checked. The proxy lets the person in by the broker's
    word, with no login of its own, and it logs in to the device with the login stored for the node; its host key is the
    one pinned here."""
    return [
        "ssh",
        "-o",
        f"ProxyCommand={shlex.join(_hop_to_the_broker(session, public_key, files))}",
        "-o",
        f'UserKnownHostsFile="{files.known_hosts}"',
        "-o",
        "StrictHostKeyChecking=yes",
        "--",
        f"{check_session_id(session.session_id)}@{PROXY_HOST}",
    ]
