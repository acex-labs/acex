"""The connection from the proxy to the device, with the login that the API handed over for this one session."""

import asyncio
import socket

import asyncssh
from acex_devkit.models.ssh_session import SshSessionAttach
from asyncssh.encryption import get_encryption_algs
from asyncssh.kex import get_kex_algs
from asyncssh.mac import get_mac_algs
from asyncssh.public_key import get_public_key_algs

from acex_session_proxy.settings import ProxySettings


class DeviceLoginRefused(Exception):
    """The device did not accept the login, or could not be reached for it."""


def split_target(target: str) -> tuple[str, int]:
    """`ip:port` (and `[ipv6]:port`) of the device, as the certificate of the session holds it."""
    host, _, port = target.rpartition(":")
    return host.strip("[]"), int(port)


def options(attach: SshSessionAttach, settings: ProxySettings) -> dict:
    """How to log in. The device's host key is not pinned: the proxy has none to compare it with, and the tunnel it goes
    through ends at the device that the node's address names."""
    login = attach.login
    found: dict = {
        "username": login.username,
        "known_hosts": None,
        "encoding": None,
        "login_timeout": settings.device_timeout_seconds,
        "keepalive_interval": 30,
        "agent_path": None,
    }
    if login.private_key:
        found["client_keys"] = [asyncssh.import_private_key(login.private_key, login.passphrase)]
        found["password"] = None
    else:
        found["password"] = login.password
        found["client_keys"] = None
    if settings.device_legacy_algorithms:
        # Everything the library can speak, in the order it prefers, so that the modern ones still come first.
        found["kex_algs"] = _names(get_kex_algs())
        found["encryption_algs"] = _names(get_encryption_algs())
        found["mac_algs"] = _names(get_mac_algs())
        found["server_host_key_algs"] = _names(get_public_key_algs())
        found["signature_algs"] = _names(get_public_key_algs())
    return found


def _names(algorithms) -> list[str]:
    """The library lists the names of its algorithms as bytes and takes them as text."""
    return [name.decode("ascii") if isinstance(name, bytes) else name for name in algorithms]


async def connect(
    attach: SshSessionAttach, settings: ProxySettings, *, sock: socket.socket | None = None
) -> asyncssh.SSHClientConnection:
    """Log in to the device, over `sock` (the stream that the broker made to it) or, with none, straight to it."""
    host, port = split_target(attach.target)
    try:
        chosen = options(attach, settings)
        if sock is not None:
            return await asyncio.wait_for(
                asyncssh.connect(host, port, sock=sock, **chosen), settings.device_timeout_seconds
            )
        return await asyncio.wait_for(asyncssh.connect(host, port, **chosen), settings.device_timeout_seconds)
    except asyncssh.PermissionDenied as exc:
        raise DeviceLoginRefused("the device did not accept the stored login") from exc
    except TimeoutError as exc:
        raise DeviceLoginRefused("the device did not answer in time") from exc
    except Exception as exc:
        # Whatever else goes wrong in logging in is the device's to answer for, as far as the person is told.
        raise DeviceLoginRefused(f"the device could not be logged in to ({type(exc).__name__})") from exc
