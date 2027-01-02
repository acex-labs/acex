"""The listener the broker dials, and the limits around the sessions it carries."""

import asyncio
import contextlib
import logging
import ssl

from acex_session_proxy import header, tls
from acex_session_proxy.session import Relay, Services

logger = logging.getLogger("acex_session_proxy")

#: How long a session gets to end when the proxy stops, in seconds.
STOP_GRACE = 10.0


class ProxyServer:
    def __init__(self, services: Services, contexts: tls.Reloading | None):
        self.services = services
        self._contexts = contexts
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task] = set()

    @property
    def port(self) -> int:
        return self._server.sockets[0].getsockname()[1]

    async def start(self, port: int | None = None) -> None:
        """Listen on the configured port, or on `port` (0 for any free one, which is what the tests use)."""
        settings = self.services.settings
        self._server = await asyncio.start_server(
            self._accept, settings.front_host, settings.front_port if port is None else port
        )
        logger.info(f"the session proxy listens on {settings.front_host}:{self.port} ({settings.mode} mode)")

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._connections.add(task)
        try:
            await self._serve(reader, writer)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("a connection ended with an error")
        finally:
            self._connections.discard(task)
            with contextlib.suppress(Exception):
                writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        settings = self.services.settings
        if len(self.services.sessions) >= settings.max_sessions:
            logger.warning("a connection was turned away: the proxy serves as many sessions as it may")
            return
        session_id = None
        if settings.mode == "broker":
            try:
                try:
                    await writer.start_tls(self._contexts.get(), ssl_handshake_timeout=settings.header_timeout_seconds)
                except (ConnectionError, ssl.SSLEOFError):
                    # It connected and went away without a handshake, as the health probe of an orchestrator does. It is
                    # not worth a warning every few seconds: a warning that means something has to stay visible.
                    logger.debug("a connection went away without a handshake")
                    return
                tls.require_name(writer.get_extra_info("peercert"), settings.front_allowed_names)
                session_id = header.parse(await header.read_line(reader, settings.header_timeout_seconds))
            except (ssl.SSLError, OSError, TimeoutError, tls.TlsError, header.HeaderError) as exc:
                logger.warning(f"a connection was turned away: {type(exc).__name__}: {exc}")
                return
        relay = Relay(self.services)
        self.services.sessions.add(relay)
        try:
            await relay.run(reader, writer, session_id)
        finally:
            self.services.sessions.discard(relay)

    async def stop(self) -> None:
        """Stop taking connections, end the sessions that run and wait for them to write down the rest."""
        if self._server is not None:
            self._server.close()
        for relay in list(self.services.sessions):
            relay.end("proxy_stopping", "The session ended: the session proxy is stopping.")
        if self._connections:
            _, pending = await asyncio.wait(self._connections, timeout=STOP_GRACE)
            for task in pending:
                task.cancel()
        if self._server is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 2)
