import argparse
import asyncio
import contextlib
import logging
import os
import signal
import sys

import asyncssh
from acex_client import Acex
from acex_client.auth import AuthorizationCodeAuth, create_auth_provider
from acex_client.exceptions import AcexError
from pydantic import ValidationError

from acex_session_proxy import tls
from acex_session_proxy.api import SessionApi
from acex_session_proxy.server import ProxyServer
from acex_session_proxy.session import Services
from acex_session_proxy.settings import ProxySettings

logger = logging.getLogger("acex_session_proxy")


class StartupError(Exception):
    """The proxy cannot start, for a reason it can explain."""


def connect_client() -> Acex:
    """The proxy's service account, configured from the ACEX_* variables. Never a browser login: nobody is there."""
    base_url = os.environ.get("ACEX_BASE_URL", "http://127.0.0.1:8080/")
    auth = create_auth_provider(f"{base_url.rstrip('/')}/api/v1")
    if isinstance(auth, AuthorizationCodeAuth):
        raise StartupError("The backend requires login: set ACEX_CLIENT_ID and ACEX_CLIENT_SECRET.")
    return Acex.from_env(base_url, auth=auth)


def read_host_key(path: str | None) -> asyncssh.SSHKey:
    if not path:
        raise StartupError("ACEX_SESSION_PROXY_HOST_KEY_FILE is not set. Make one with `acex-session-proxy host-key`.")
    try:
        return asyncssh.read_private_key(path)
    except (OSError, asyncssh.KeyImportError) as exc:
        raise StartupError(
            f"The host key {path} cannot be read ({exc}). Make one with `acex-session-proxy host-key`."
        ) from exc


def host_key_command(path: str | None) -> int:
    """Make the host key of the proxy if there is none, and print its public half: the line that goes in
    ACEX_SSH_SESSIONS_PROXY_HOST_KEY of the API."""
    if not path:
        print("Say where with --file or ACEX_SESSION_PROXY_HOST_KEY_FILE.", file=sys.stderr)
        return 2
    if not os.path.exists(path):
        key = asyncssh.generate_private_key("ssh-ed25519")
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as file:
            file.write(key.export_private_key())
        print(f"Made {path}", file=sys.stderr)
    key = asyncssh.read_private_key(path)
    print(key.export_public_key().decode().strip())
    return 0


async def serve(settings: ProxySettings) -> None:
    host_key = read_host_key(settings.host_key_file)
    client = connect_client()
    services = Services(
        settings=settings,
        api=SessionApi(client, settings.api_timeout_seconds),
        host_key=host_key,
        back_contexts=tls.client_contexts(settings) if settings.mode == "broker" else None,
    )
    contexts = tls.server_contexts(settings) if settings.mode == "broker" else None
    if contexts is not None:
        contexts.get()
        services.back_contexts.get()
    server = ProxyServer(services, contexts)
    await server.start()
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(name, stopping.set)
    if settings.mode == "local":
        logger.warning("LOCAL MODE: anyone who reaches the port and knows a session id can take the session")
    await stopping.wait()
    logger.info("stopping")
    await server.stop()
    client.close()


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Their lines say nothing the proxy's own do not say better, and one is written for every call and every channel.
    for noisy in ("httpx", "asyncssh"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="acex-session-proxy")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the proxy (the default)")
    make = commands.add_parser("host-key", help="make the SSH host key of the proxy and print its public half")
    make.add_argument("--file", help="where the key is (default ACEX_SESSION_PROXY_HOST_KEY_FILE)")
    arguments = parser.parse_args()
    try:
        if arguments.command == "host-key":
            sys.exit(host_key_command(arguments.file or os.environ.get("ACEX_SESSION_PROXY_HOST_KEY_FILE")))
        settings = ProxySettings()
        asyncio.run(serve(settings))
    except ValidationError as exc:
        logger.error("The settings are not complete: " + "; ".join(e["msg"] for e in exc.errors()))
        sys.exit(1)
    except (StartupError, AcexError, OSError) as exc:
        logger.error(f"The session proxy could not start: {exc}")
        sys.exit(1)
