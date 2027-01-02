"""What ACEX checks of a certificate that Vault signed, before it is put on a queue: that it is for this session and
this device and holds nothing the agent would refuse. The signature is not checked here: the agent checks it against
the key of the CA, and Vault is reached over TLS."""

import base64
import struct
from dataclasses import dataclass
from datetime import UTC, datetime

from acex.ssh_sessions.errors import SshSessionError

_USER = 1
#: The value of the extension that marks a session as one through the session proxy.
PROXY_MODE = "proxy"
#: How many strings the public key of a certificate holds, after the nonce, by the type of the key.
_KEY_STRINGS = {
    "ssh-ed25519-cert-v01@openssh.com": 1,
    "sk-ssh-ed25519-cert-v01@openssh.com": 2,
    "ecdsa-sha2-nistp256-cert-v01@openssh.com": 2,
    "ecdsa-sha2-nistp384-cert-v01@openssh.com": 2,
    "ecdsa-sha2-nistp521-cert-v01@openssh.com": 2,
    "sk-ecdsa-sha2-nistp256-cert-v01@openssh.com": 3,
    "ssh-rsa-cert-v01@openssh.com": 2,
}


@dataclass(frozen=True)
class Certificate:
    principals: list[str]
    valid_after: datetime
    valid_before: datetime
    critical_options: dict[str, bytes]
    extensions: dict[str, bytes]
    user: bool


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.at = 0

    def take(self, size: int) -> bytes:
        if self.at + size > len(self.data):
            raise ValueError("it ends too early")
        chunk = self.data[self.at : self.at + size]
        self.at += size
        return chunk

    def number(self, fmt: str) -> int:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> bytes:
        return self.take(self.number(">I"))

    def strings(self) -> list[bytes]:
        inner = _Reader(self.string())
        found = []
        while inner.at < len(inner.data):
            found.append(inner.string())
        return found

    def pairs(self) -> dict[str, bytes]:
        """The options or extensions of a certificate: a name and its data, which holds the value as a string of its
        own when there is one."""
        inner = _Reader(self.string())
        found = {}
        while inner.at < len(inner.data):
            name = inner.string().decode()
            data = inner.string()
            found[name] = data
            if data:
                value = _Reader(data)
                try:
                    wrapped = value.string()
                except ValueError:
                    continue
                if value.at == len(data):
                    found[name] = wrapped
        return found


def parse(line: str) -> Certificate:
    """The parts of a certificate in the format of `authorized_keys` that ACEX checks."""
    try:
        kind, blob, *_ = line.split()
        if kind not in _KEY_STRINGS:
            raise ValueError(f"the type {kind} is not a certificate ACEX knows")
        reader = _Reader(base64.b64decode(blob, validate=True))
        if reader.string().decode() != kind:
            raise ValueError("the type inside differs from the one in front")
        reader.string()  # the nonce
        for _ in range(_KEY_STRINGS[kind]):
            reader.string()
        reader.number(">Q")  # the serial
        user = reader.number(">I") == _USER
        reader.string()  # the key id
        principals = [name.decode() for name in reader.strings()]
        valid_after = reader.number(">Q")
        valid_before = reader.number(">Q")
        critical_options = reader.pairs()
        extensions = reader.pairs()
    except (ValueError, struct.error, UnicodeDecodeError) as exc:
        raise SshSessionError(502, f"Vault gave a certificate ACEX cannot read: {exc}") from exc
    return Certificate(
        principals=principals,
        valid_after=datetime.fromtimestamp(valid_after, UTC),
        valid_before=datetime.fromtimestamp(valid_before, UTC),
        critical_options=critical_options,
        extensions=extensions,
        user=user,
    )


def check(
    line: str,
    session_id: str,
    extension: str,
    target: str,
    now: datetime | None = None,
    mode_extension: str | None = None,
) -> Certificate:
    """Parse the certificate and refuse one that is not for this session and this device, or that the agent would not
    take. For a session through the proxy, `mode_extension` names the extension that must say so."""
    certificate = parse(line)
    now = now or datetime.now(UTC)
    problems = []
    if not certificate.user:
        problems.append("it is not a user certificate")
    if certificate.principals != [session_id]:
        problems.append("its one principal is not the session")
    if certificate.extensions.get(extension) != target.encode():
        problems.append(f"its extension {extension} does not hold the address of the device")
    if mode_extension is not None and certificate.extensions.get(mode_extension) != PROXY_MODE.encode():
        problems.append(f"its extension {mode_extension} does not say that the session goes through the proxy")
    if certificate.critical_options:
        problems.append("it has critical options")
    if certificate.valid_before <= now:
        problems.append("it has already ended")
    if problems:
        raise SshSessionError(
            502,
            "Vault signed a certificate that the agent would refuse: " + ", ".join(problems) + ". "
            "Check the role of the SSH secrets engine (its allowed extensions and critical options).",
        )
    return certificate
