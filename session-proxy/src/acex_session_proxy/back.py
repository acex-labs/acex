"""The connection from the proxy to the broker's internal listener, where the broker joins it to the device through
the agent."""

import asyncio
import contextlib

from acex_session_proxy import header
from acex_session_proxy.settings import ProxySettings
from acex_session_proxy.tls import Reloading


class BrokerRefused(Exception):
    """The broker did not open the way to the device. `reason` is what it said, or a word of ours."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


#: What the broker says when it does not open the way, and what the person is told of it.
_ERRORS = {
    "bad request": "The session proxy's request was not understood by the broker.",
    "session not found": "The broker does not know this session.",
    "session not attached": "The broker has not received the person's connection for this session.",
    "agent unreachable": "The agent that reaches the device cannot be reached.",
}


def explain(reason: str) -> str:
    return _ERRORS.get(reason, "The broker could not open the way to the device.")


async def dial(
    settings: ProxySettings, contexts: Reloading, session_id: str
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open the way for one session: connect over mutual TLS, say which session, and wait for the broker's `OK`."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                settings.broker_host,
                settings.broker_port,
                ssl=contexts.get(),
                server_hostname=settings.broker_name,
                ssl_handshake_timeout=settings.device_timeout_seconds,
            ),
            settings.device_timeout_seconds,
        )
    except (OSError, TimeoutError) as exc:
        raise BrokerRefused("the broker could not be reached") from exc
    try:
        writer.write(header.encode(session_id))
        await writer.drain()
        answer = (await header.read_line(reader, settings.device_timeout_seconds)).decode("ascii", "replace").strip()
    except (header.HeaderError, OSError) as exc:
        await _close(writer)
        raise BrokerRefused("the broker did not answer") from exc
    if answer != "OK":
        await _close(writer)
        raise BrokerRefused(answer[4:] if answer.startswith("ERR ") else "the broker said something unexpected")
    return reader, writer


async def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), 2)
