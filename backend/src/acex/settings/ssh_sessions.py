"""SSH sessions to devices behind a jumphost: who may open one, who signs the certificate and where the job goes.

A person asks ACEX for a session to a node. The person has logged in twice: to ACEX as always, and a second time,
just now, with a security key, to the identity provider that Vault trusts. The second token travels next to the first.
ACEX checks that it is a recent login of the same person with the right client, logs in to Vault with it as that
person and asks Vault to sign the person's public key for this one session, so that Vault still sees who asks and
signs only what that person's own policy allows. The certificate carries the address of the device, so that nothing a
person sends can widen the target. ACEX then puts the certificate on the queue of the agent that reaches the node's
site and waits for the agent to say it is ready.

  ACEX_SSH_SESSIONS_BROKER=broker.example.net:2222
  ACEX_SSH_SESSIONS_BROKER_HOST_KEY="ssh-ed25519 AAAA..."
  ACEX_SSH_SESSIONS_TARGET_EXTENSION=...                 # the extension of the certificate the agent reads
  ACEX_SSH_SESSIONS_KEY_ISSUER_URL=https://login.example.net/realms/keys   # where the key login is made
  ACEX_SSH_SESSIONS_KEY_CLIENT_ID=...                    # the client whose login always asks for the security key
  ACEX_SSH_SESSIONS_VAULT_ADDR=https://vault.example.net:8200
  ACEX_SSH_SESSIONS_VAULT_LOGIN_MOUNT=...                # where Vault takes the key token (a JWT role)
  ACEX_SSH_SESSIONS_VAULT_LOGIN_ROLE=...
  ACEX_SSH_SESSIONS_VAULT_SIGN_ROLE=...                  # the role of the SSH secrets engine that signs
  ACEX_SSH_SESSIONS_RABBITMQ_HOST=...                    # the broker of the agents, with its own vhost and login

Off until every one of these is set.

A session can also end in the session proxy of ACEX instead of at the device: the proxy logs in to the device with the
login stored for the node and records the lines that are typed. That is used for a node with a stored login, once these
two are set as well (the proxy itself is a service of its own, see docs/guides/ssh-sessions.md):

  ACEX_SSH_SESSIONS_MODE_EXTENSION=...                   # the extension that marks a session as one through the proxy
  ACEX_SSH_SESSIONS_PROXY_HOST_KEY="ssh-ed25519 AAAA..." # the host key of the proxy, which the person's ssh checks
"""

import re
from typing import Any

from acex.settings.section import Section
from acex.settings.sections import RabbitMQSettings
from pydantic import Field, field_validator


class SshSessionBrokerSettings(RabbitMQSettings, name="ssh_sessions.rabbitmq"):
    """The RabbitMQ broker the agents listen on, with a vhost and a login of its own: the jobs of the workers are not
    on it. The user needs to configure and read the queue for the replies (`<reply_queue_prefix>.<session id>`) and to
    write to the default exchange, to put a job on the queue of an agent. It does not need to see the queue of an agent.

    The `worker_*` settings do not apply here.
    """

    vhost: str = "sessions"


class SshSessionSettings(Section, name="ssh_sessions"):
    """Opening an SSH session to a node through the agent of its site."""

    #: Where the person connects, as host:port. Handed to the person with the certificate.
    broker: str | None = None
    #: The broker's host key, as `<type> <key>`, handed to the person so that their ssh can check the broker.
    broker_host_key: str | None = None
    #: The extension of the certificate that holds the address of the device as `ip:port`. The agent reads it.
    target_extension: str | None = None
    #: How long a certificate, and with it a session, lasts. The agent refuses one that lasts longer than it allows.
    certificate_ttl_seconds: int = Field(default=600, ge=30, le=3600)
    #: The same for a session through the proxy, which is an admin's shell and not only a way to a device.
    proxy_certificate_ttl_seconds: int = Field(default=1800, ge=30, le=3600)
    #: The extension of the certificate that says the session goes through the session proxy, with the value `proxy`.
    #: The broker reads it to send the person's connection to the proxy instead of to the agent. Without it, and
    #: without `proxy_host_key`, every session is a tunnel.
    mode_extension: str | None = None
    #: The proxy's host key, as `<type> <key>`, handed to the person so that their ssh can check the proxy.
    proxy_host_key: str | None = None
    #: How long the lines typed in a session are kept, in days.
    record_retention_days: int = Field(default=90, ge=1)
    #: How long to wait for the agent to answer that the session is ready, or refused.
    reply_timeout_seconds: int = Field(default=30, ge=5, le=120)
    #: The name of the queue an agent answers on is `<prefix>.<session id>`. A login that may only configure queues of
    #: some name (a RabbitMQ permission) needs a prefix that name allows.
    reply_queue_prefix: str = "acex.reply"

    vault_addr: str | None = None
    #: Check Vault's certificate: true, false, or the path of a CA file to check it against.
    vault_verify: bool | str = True
    #: The Vault namespace, if it uses them.
    vault_namespace: str | None = None
    #: Where the auth method that takes the key token is mounted (a JWT role), and the role.
    vault_login_mount: str = "jwt"
    vault_login_role: str | None = None
    #: Where the SSH secrets engine is mounted, and the role that signs a key for a session.
    vault_sign_mount: str = "ssh"
    vault_sign_role: str | None = None

    #: The identity provider where the key login is made, and the client of it that always asks for the security key.
    #: The token of that login must name the client as its audience and its authorized party, so that a token from
    #: any other client of the same provider, which proves nothing about the key, is refused.
    key_issuer_url: str | None = None
    key_client_id: str | None = None
    #: Check the certificate of that provider: true, false, or the path of a CA file to check it against.
    key_issuer_verify: bool | str = True
    #: How long ago the person made the key login at most, in seconds.
    key_max_age_seconds: int = Field(default=300, ge=30, le=3600)
    #: Require the key token to say that the person's email is verified. The email is what ties the key login to the
    #: person who called ACEX.
    key_require_verified_email: bool = True

    rabbitmq: SshSessionBrokerSettings = Field(default_factory=SshSessionBrokerSettings)

    @field_validator("vault_verify", "key_issuer_verify", mode="before")
    @classmethod
    def _verify_is_a_flag_or_a_path(cls, value: Any) -> Any:
        if isinstance(value, str):
            flag = value.strip().lower()
            if flag in ("true", "1", "yes", "on", "t", "y"):
                return True
            if flag in ("false", "0", "no", "off", "f", "n"):
                return False
        return value

    @field_validator("reply_queue_prefix")
    @classmethod
    def _prefix_is_a_name_rabbitmq_lets_a_client_make(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value) or value.lower().startswith("amq."):
            raise ValueError("a prefix of letters, digits, dots, dashes and underscores that does not start with amq.")
        return value

    def missing(self) -> list[str]:
        """The settings that are not set yet, by their names in the environment."""
        required = {
            "ACEX_SSH_SESSIONS_BROKER": self.broker,
            "ACEX_SSH_SESSIONS_BROKER_HOST_KEY": self.broker_host_key,
            "ACEX_SSH_SESSIONS_TARGET_EXTENSION": self.target_extension,
            "ACEX_SSH_SESSIONS_VAULT_ADDR": self.vault_addr,
            "ACEX_SSH_SESSIONS_VAULT_LOGIN_ROLE": self.vault_login_role,
            "ACEX_SSH_SESSIONS_VAULT_SIGN_ROLE": self.vault_sign_role,
            "ACEX_SSH_SESSIONS_KEY_ISSUER_URL": self.key_issuer_url,
            "ACEX_SSH_SESSIONS_KEY_CLIENT_ID": self.key_client_id,
            "ACEX_SSH_SESSIONS_RABBITMQ_HOST": self.rabbitmq.host,
        }
        return [name for name, value in required.items() if not value]

    @property
    def configured(self) -> bool:
        return not self.missing()

    @property
    def proxy_configured(self) -> bool:
        """Whether a session can go through the session proxy."""
        return bool(self.mode_extension and self.proxy_host_key)
