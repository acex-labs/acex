"""What the proxy asks of the ACEX API: take a session, write the lines that were typed, say it is over. The client of
ACEX is synchronous, so every call runs in a thread and is given a time to finish."""

import asyncio
import logging

from acex_client import Acex
from acex_client.exceptions import AcexError, AcexHTTPError
from acex_devkit.models.ssh_session import (
    SshSessionAttach,
    SshSessionClose,
    SshSessionRecord,
    SshSessionRecords,
)

logger = logging.getLogger("acex_session_proxy")


class AttachRefused(Exception):
    """The API will not give this session to the proxy, and says why in words a person can read."""


class ApiUnavailable(Exception):
    """The API did not answer, or answered with an error that is not the session's fault."""


_REFUSALS = {
    403: "This proxy is not allowed to serve sessions.",
    404: "There is no such session.",
    409: "This session has already been used.",
    410: "This session has ended.",
}


class SessionApi:
    def __init__(self, client: Acex, timeout: float):
        self._client = client
        self._timeout = timeout

    async def _call(self, function, *args, **kwargs):
        try:
            return await asyncio.wait_for(asyncio.to_thread(function, *args, **kwargs), self._timeout)
        except TimeoutError as exc:
            raise ApiUnavailable("the API did not answer in time") from exc
        except AcexHTTPError:
            raise
        except AcexError as exc:
            raise ApiUnavailable(str(exc)) from exc

    async def attach(self, session_id: str) -> SshSessionAttach:
        try:
            return await self._call(self._client.operations.ssh_sessions.attach, session_id=session_id)
        except AcexHTTPError as exc:
            if exc.status_code in _REFUSALS:
                raise AttachRefused(_REFUSALS[exc.status_code]) from exc
            raise ApiUnavailable(f"the API answered {exc.status_code}") from exc

    async def record(self, session_id: str, records: list[SshSessionRecord]) -> int:
        """The highest sequence number that the API has stored without a gap."""
        try:
            stored = await self._call(
                self._client.operations.ssh_sessions.record, session_id, SshSessionRecords(records=records)
            )
        except AcexHTTPError as exc:
            raise ApiUnavailable(f"the API answered {exc.status_code}") from exc
        return stored.stored_up_to

    async def close(self, session_id: str, reason: str) -> None:
        payload = SshSessionClose(reason=reason[:100])
        try:
            await self._call(self._client.operations.ssh_sessions.close, session_id=session_id, payload=payload)
        except AcexHTTPError as exc:
            raise ApiUnavailable(f"the API answered {exc.status_code}") from exc
