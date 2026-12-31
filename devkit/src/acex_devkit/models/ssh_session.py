import base64
import binascii
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

#: The kinds of public key an SSH session can be signed for: the key types of OpenSSH, with those that live on a
#: security key (`sk-`) among them.
SSH_KEY_TYPES = (
    "ssh-ed25519",
    "sk-ssh-ed25519@openssh.com",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ecdsa-sha2-nistp256@openssh.com",
    "ssh-rsa",
)

MAX_PUBLIC_KEY_LENGTH = 4096


class SshSessionRequest(BaseModel):
    """What a person sends to get a session to a node: the public key their own `ssh` will log in with. ACEX makes no
    key for anyone."""

    #: One line in the format of `authorized_keys`: the key type, the key and, if wanted, a comment.
    public_key: str = Field(max_length=MAX_PUBLIC_KEY_LENGTH)

    @field_validator("public_key")
    @classmethod
    def _is_one_public_key(cls, value: str) -> str:
        line = value.strip()
        if not line or "\n" in line or "\r" in line:
            raise ValueError("give one public key on one line, as in authorized_keys")
        parts = line.split(None, 2)
        if len(parts) < 2 or parts[0] not in SSH_KEY_TYPES:
            raise ValueError(f"the key type must be one of {', '.join(SSH_KEY_TYPES)}")
        try:
            base64.b64decode(parts[1], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("the key is not base64") from exc
        return line


class SshSession(BaseModel):
    """What a person needs to connect: the session, where to connect and the certificate that lets them in."""

    #: The principal of the certificate, and the user name to give the broker.
    session_id: str
    #: The agent that carries the session.
    agent_id: str
    #: Where the broker listens, as host:port.
    broker: str
    #: The broker's host key, as `<type> <key>`: what follows the host in a line of known_hosts.
    broker_host_key: str
    #: The certificate for the key of the request, in the format of `authorized_keys`.
    certificate: str
    #: When the certificate ends, and with it the session.
    expires_at: datetime
