"""A byte stream handed to asyncssh. asyncssh serves and connects over a socket, and the streams of the broker are TLS
streams, so a pair of local TCP sockets joins them: asyncssh gets one end and two copy tasks carry the bytes between
the other end and the stream."""

import asyncio
import contextlib
import logging
import socket

logger = logging.getLogger("acex_session_proxy")

CHUNK = 65536


async def local_pair() -> tuple[socket.socket, socket.socket]:
    """Two connected sockets on the loopback, with an address each (asyncssh wants one of the peer)."""
    loop = asyncio.get_running_loop()
    listener = socket.create_server(("127.0.0.1", 0))
    listener.setblocking(False)
    client = socket.socket()
    client.setblocking(False)
    try:
        _, (server, peer) = await asyncio.gather(
            loop.sock_connect(client, listener.getsockname()), loop.sock_accept(listener)
        )
    except BaseException:
        client.close()
        raise
    finally:
        listener.close()
    if peer != client.getsockname():
        # Something else on this computer got in between; the pair is not the two ends of one connection.
        server.close()
        client.close()
        raise OSError("a local connection was made by someone else")
    server.setblocking(False)
    return client, server


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (OSError, asyncio.IncompleteReadError):
        pass
    except Exception as exc:
        logger.info(f"a stream ended with {type(exc).__name__}")


async def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), 2)


class Link:
    """A stream (reader and writer) and the socket that asyncssh runs over. Whichever side ends first ends both."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self.sock: socket.socket | None = None
        self._tasks: list[asyncio.Task] = []
        self._local_writer: asyncio.StreamWriter | None = None
        self.ended = asyncio.Event()

    async def start(self) -> socket.socket:
        """Begin carrying bytes, and return the socket for asyncssh."""
        mine, theirs = await local_pair()
        local_reader, self._local_writer = await asyncio.open_connection(sock=mine)
        self._tasks = [
            asyncio.create_task(self._run(_copy(self.reader, self._local_writer))),
            asyncio.create_task(self._run(_copy(local_reader, self.writer))),
        ]
        self.sock = theirs
        return theirs

    async def _run(self, copying) -> None:
        try:
            await copying
        finally:
            self.ended.set()

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._local_writer is not None:
            await _close(self._local_writer)
        await _close(self.writer)
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.close()
        self.ended.set()
