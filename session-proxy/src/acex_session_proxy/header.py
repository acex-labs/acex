"""The one line that opens a stream between the proxy and the broker, in either direction: `SESSION-RELAY/1 <S>\n`,
where S is the session id."""

import asyncio
import re

PREFIX = "SESSION-RELAY/1"
#: The longest line, with its line feed.
MAX_LENGTH = 256
SESSION_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")


class HeaderError(Exception):
    """The line is not one the proxy takes."""


def encode(session_id: str) -> bytes:
    if not SESSION_ID.fullmatch(session_id):
        raise HeaderError("a session id is 1 to 128 of letters, digits, dot, underscore and dash")
    return f"{PREFIX} {session_id}\n".encode("ascii")


def parse(line: bytes) -> str:
    """The session id of the line. Nothing but the exact form is taken: ASCII, one space, the id, a line feed."""
    if len(line) > MAX_LENGTH or not line.endswith(b"\n"):
        raise HeaderError("the header is too long or has no end")
    try:
        text = line[:-1].decode("ascii")
    except UnicodeDecodeError as exc:
        raise HeaderError("the header is not ASCII") from exc
    prefix, space, session_id = text.partition(" ")
    if prefix != PREFIX or not space or not SESSION_ID.fullmatch(session_id):
        raise HeaderError("the header is not 'SESSION-RELAY/1 <session id>'")
    return session_id


async def read_line(reader: asyncio.StreamReader, timeout: float) -> bytes:
    """One line of at most MAX_LENGTH bytes, read byte by byte so that nothing after it is taken from the stream.
    Raises HeaderError for a line that is too long, for a stream that ends first, and for silence."""
    line = bytearray()

    async def read() -> bytes:
        while len(line) < MAX_LENGTH:
            byte = await reader.read(1)
            if not byte:
                raise HeaderError("the stream ended before the header did")
            line.extend(byte)
            if byte == b"\n":
                return bytes(line)
        raise HeaderError("the header is too long")

    try:
        return await asyncio.wait_for(read(), timeout)
    except TimeoutError as exc:
        raise HeaderError("no header came in time") from exc
