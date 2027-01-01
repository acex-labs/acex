import base64
import binascii
from datetime import datetime
from typing import Literal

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
    #: `auto` lets ACEX decide: a session through the session proxy when the node has a stored login and the proxy is
    #: set up, a tunnel to the device otherwise. `tunnel` and `proxy` ask for one of them, and are refused when it
    #: cannot be had.
    mode: Literal["auto", "tunnel", "proxy"] = "auto"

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
    #: `tunnel`: the person's ssh ends at the device, which asks for its own login. `proxy`: it ends in the session
    #: proxy of ACEX, which logs in to the device with the stored login and records what is typed.
    mode: Literal["tunnel", "proxy"] = "tunnel"
    #: The session proxy's host key, as `<type> <key>`, for a session in proxy mode: the person's ssh ends there.
    proxy_host_key: str | None = None


#: The most a single typed line can be, in characters. A longer one is cut by the proxy.
MAX_RECORDED_LINE = 2000
#: The most lines one call to write records takes.
MAX_RECORDS_PER_CALL = 200


class SshSessionLogin(BaseModel):
    """The login of a device, handed to the session proxy for one session and never to a person. Which of the secrets
    are set depends on the type of the credential: `userpass` has a password, `ssh_key` a private key and maybe a
    passphrase."""

    credential_id: int
    credential_name: str
    credential_type: str
    username: str
    password: str | None = None
    private_key: str | None = None
    passphrase: str | None = None


class SshSessionAttach(BaseModel):
    """What the session proxy gets when a person's connection for a session arrives: who it is, which device, until
    when, and the login to use."""

    session_id: str
    #: The person who opened the session.
    actor: str
    node_id: int
    hostname: str
    #: `ip:port` of the device, as the certificate of the session holds it.
    target: str
    expires_at: datetime
    login: SshSessionLogin


class SshSessionRecord(BaseModel):
    """One line the person typed, in the order it was finished, with the secrets it held replaced."""

    seq: int = Field(ge=1)
    at: datetime
    line: str = Field(max_length=MAX_RECORDED_LINE)


class SshSessionRecords(BaseModel):
    records: list[SshSessionRecord] = Field(max_length=MAX_RECORDS_PER_CALL)


class SshSessionRecorded(BaseModel):
    """The highest sequence number from 1 and up that is stored without a gap: what the proxy may forget."""

    stored_up_to: int


class SshSessionClose(BaseModel):
    """Why a session ended, as a short word the proxy chose: `person_left`, `device_closed`, `certificate_ended`,
    `idle`, `record_failed` and the like."""

    reason: str = Field(min_length=1, max_length=100)


class SshSessionInfo(BaseModel):
    """A session of the proxy, for the person who reviews them."""

    session_id: str
    actor: str
    node_id: int
    hostname: str
    agent_id: str
    target: str
    mode: Literal["tunnel", "proxy"]
    opened_at: datetime
    expires_at: datetime
    attached_at: datetime | None = None
    closed_at: datetime | None = None
    close_reason: str | None = None
    commands: int = 0


class SshSessionList(BaseModel):
    items: list[SshSessionInfo]
    total: int


class SshSessionCommand(BaseModel):
    seq: int
    at: datetime
    line: str


class SshSessionCommands(BaseModel):
    session_id: str
    #: The lines are what was typed, as well as the proxy could tell: a line edited with tab completion or the
    #: history may not read as it did on the device. The secrets are replaced, by rule, not by certainty.
    items: list[SshSessionCommand]
    total: int
