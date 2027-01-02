"""What the session proxy is told by its environment, as `ACEX_SESSION_PROXY_<NAME>`.

The service account that talks to the ACEX API is the client's own: ACEX_BASE_URL, ACEX_CLIENT_ID and
ACEX_CLIENT_SECRET.

  HOST_KEY_FILE                                  the SSH host key of the proxy (made by `acex-session-proxy host-key`)

The broker reaches the proxy over mutual TLS, and the proxy reaches the broker the same way:

  FRONT_PORT                                     where the broker connects (8022)
  FRONT_CERT_FILE, FRONT_KEY_FILE                the server certificate of the proxy
  FRONT_CA_FILE                                  the CA that the certificate of the broker must come from
  FRONT_ALLOWED_NAMES                            the DNS names the certificate of the broker may carry
  BROKER_HOST, BROKER_PORT                       the internal listener of the broker
  BROKER_SERVER_NAME                             the DNS name on its certificate, if it is not the host
  BACK_CERT_FILE, BACK_KEY_FILE                  the client certificate of the proxy
  BACK_CA_FILE                                   the CA that the certificate of the broker's listener must come from

The certificate files are read again for every connection, so a renewed certificate is used without a restart.
"""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class ProxySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ACEX_SESSION_PROXY_", extra="ignore")

    #: `broker`: the person's connection comes from the broker over mutual TLS and the device is reached through the
    #: broker. `local`: for trying the proxy on one computer, with no broker. The person's ssh connects straight to
    #: the proxy, the session is named by the user name of that ssh, and the proxy dials the device itself. It offers
    #: no protection: anyone who reaches the port and knows a session id can take the session.
    mode: Literal["broker", "local"] = "broker"

    front_host: str = "0.0.0.0"
    front_port: int = Field(default=8022, ge=1, le=65535)
    front_cert_file: str | None = None
    front_key_file: str | None = None
    #: The CA that the certificate of the broker must come from.
    front_ca_file: str | None = None
    #: The DNS names the certificate of the broker may carry. Without any, every certificate from the CA is let in.
    front_allowed_names: Annotated[list[str], NoDecode] = []

    broker_host: str | None = None
    broker_port: int = Field(default=8023, ge=1, le=65535)
    #: The DNS name the certificate of the broker's listener must carry. Defaults to the host.
    broker_server_name: str | None = None
    back_cert_file: str | None = None
    back_key_file: str | None = None
    back_ca_file: str | None = None

    host_key_file: str | None = None

    #: How long the person may go without typing before the session ends, in seconds.
    idle_seconds: float = Field(default=300, gt=0)
    #: How many sessions at most, at once.
    max_sessions: int = Field(default=64, ge=1)
    #: The lines typed that the API has not acknowledged may be this old or this many bytes; beyond that the person
    #: is cut off, because what they type is no longer written down.
    record_window_seconds: float = Field(default=30.0, gt=0)
    record_window_bytes: int = Field(default=65536, ge=1)
    #: How often the typed lines are sent to the API.
    record_flush_seconds: float = Field(default=1.0, gt=0)
    #: How long a call to the API may take.
    api_timeout_seconds: float = Field(default=10.0, gt=0)
    #: How long the person's side has to say which session it is, in seconds.
    header_timeout_seconds: float = Field(default=10.0, gt=0)
    #: How long to wait for a device to take the connection and the login, in seconds.
    device_timeout_seconds: float = Field(default=30.0, gt=0)
    #: Add the old key exchanges and ciphers that older devices (IOS, IOS XE) still speak, after the modern ones.
    device_legacy_algorithms: bool = False

    @field_validator("front_allowed_names", mode="before")
    @classmethod
    def _names_from_a_list_of_words(cls, value):
        if isinstance(value, str):
            return [name.strip() for name in value.replace(",", " ").split() if name.strip()]
        return value

    @model_validator(mode="after")
    def _files_come_in_sets(self) -> "ProxySettings":
        if self.mode == "broker":
            missing = [
                f"ACEX_SESSION_PROXY_{name.upper()}"
                for name in (
                    "front_cert_file",
                    "front_key_file",
                    "front_ca_file",
                    "broker_host",
                    "back_cert_file",
                    "back_key_file",
                    "back_ca_file",
                )
                if not getattr(self, name)
            ]
            if missing:
                raise ValueError("these are needed to serve the broker: " + ", ".join(missing))
        return self

    @property
    def broker_name(self) -> str | None:
        return self.broker_server_name or self.broker_host
