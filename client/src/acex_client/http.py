from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from acex_client.auth.provider import AuthProvider
from acex_client.exceptions import (
    AcexAuthError,
    AcexConflictError,
    AcexConnectionError,
    AcexHTTPError,
    AcexKeyLoginRequired,
    AcexNotFoundError,
    AcexPermissionError,
    AcexServerError,
    AcexTimeoutError,
    AcexValidationError,
)

_CHALLENGE_PARAMETER = re.compile(r'(\w+)="([^"]*)"')


def _key_login_challenge(headers: httpx.Headers | None) -> tuple[str, str, int | None] | None:
    """What an API answers a request that holds no recent login with the security key (`key_login_required`): the
    identity provider and the client of that login, and the greatest age of the login in seconds."""
    challenge = (headers or {}).get("WWW-Authenticate", "")
    parameters = dict(_CHALLENGE_PARAMETER.findall(challenge))
    if parameters.get("error") != "key_login_required":
        return None
    issuer_url, client_id = parameters.get("key_issuer", ""), parameters.get("key_client_id", "")
    if not issuer_url or not client_id:
        return None
    max_age = parameters.get("max_age", "")
    return issuer_url, client_id, int(max_age) if max_age.isdigit() else None


_STATUS_MAP: dict[int, type[AcexHTTPError]] = {
    401: AcexAuthError,
    403: AcexPermissionError,
    404: AcexNotFoundError,
    409: AcexConflictError,
    422: AcexValidationError,
}


SESSION_HEADER = "X-ACEX-Session"
#: The access token of the login with the security key. It logs in to Vault as the person, so it goes to the API and
#: nowhere else.
KEY_TOKEN_HEADER = "X-Acex-Key-Token"
_SESSION_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def is_session_id(value: object) -> bool:
    """Whether `value` is something the API accepts as a session id: 1 to 64 letters, digits, dots, dashes and
    underscores."""
    return isinstance(value, str) and _SESSION_ID.match(value) is not None


class _BearerAuth(httpx.Auth):
    """httpx.Auth that injects a Bearer token from an AuthProvider on each request."""

    def __init__(self, auth: AuthProvider):
        self._auth = auth

    def auth_flow(self, request: httpx.Request) -> Iterator[httpx.Request]:
        token = self._auth.get_token()
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        yield request


class RestClient:
    """Thin wrapper around httpx.Client that maps responses to Acex* exceptions.

    All higher layers (Resource mixins, @action, @stream) call `request()`
    / `stream()` here. URL is built by the caller as a path relative to
    `base_url` (e.g. `/inventory/sites/42`).
    """

    def __init__(
        self,
        base_url: str,
        auth: AuthProvider,
        *,
        verify: bool = True,
        timeout: float = 30.0,
        session_id: str | Callable[[], str | None] | None = None,
    ):
        self.base_url = base_url
        self.auth = auth
        self.verify = verify
        if session_id is None:
            session_id = "c-" + uuid.uuid4().hex[:16]
        if isinstance(session_id, str) and not is_session_id(session_id):
            raise ValueError(f"session_id must be 1 to 64 letters, digits, dots, dashes or underscores: {session_id!r}")
        self._session_id = session_id
        self._host = httpx.URL(base_url).host
        self._client = httpx.Client(
            base_url=base_url,
            auth=_BearerAuth(auth),
            verify=verify,
            timeout=timeout,
            follow_redirects=True,
            event_hooks={"request": [self._add_session_id]},
        )

    @property
    def session_id(self) -> str | None:
        """The session id that is sent now: the one given or made for this client, or what the function gives."""
        value = self._session_id() if callable(self._session_id) else self._session_id
        return value if is_session_id(value) else None

    def _add_session_id(self, request: httpx.Request) -> None:
        # Only to the API: a redirect carries the headers of the call on to its next hop, so they are taken off there.
        if request.url.host != self._host:
            request.headers.pop(SESSION_HEADER, None)
            request.headers.pop(KEY_TOKEN_HEADER, None)
            return
        session_id = self.session_id
        if session_id:
            request.headers[SESSION_HEADER] = session_id

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> RestClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        raw: bool = False,
        timeout: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """`timeout`, in seconds, replaces the client's for this request."""
        try:
            response = self._client.request(
                method,
                path,
                params=params,
                json=json,
                headers=headers,
                timeout=httpx.USE_CLIENT_DEFAULT if timeout is None else timeout,
            )
        except httpx.TimeoutException as e:
            raise AcexTimeoutError(str(e)) from e
        except httpx.ConnectError as e:
            raise AcexConnectionError(str(e)) from e
        return self._handle(response, raw=raw)

    def download(self, path: str, *, params: dict[str, Any] | None = None) -> bytes:
        """Issue a GET request and return raw binary content (response.content)."""
        try:
            response = self._client.get(path, params=params)
        except httpx.TimeoutException as e:
            raise AcexTimeoutError(str(e)) from e
        except httpx.ConnectError as e:
            raise AcexConnectionError(str(e)) from e
        if response.status_code == 204:
            return b""
        if response.status_code >= 400:
            self._raise_for_status(response.status_code, response.text)
        return response.content

    def stream(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Iterator[str]:
        """Issue a request expecting an SSE text/event-stream response.

        Yields the `data:` field of each SSE event as a string. Lines that
        are not `data:` lines (e.g. `event:` or comments) are skipped.
        """
        try:
            with self._client.stream("POST", path, params=params, json=json) as response:
                if response.status_code >= 400:
                    response.read()
                    self._raise_for_status(response.status_code, response.text)
                for line in response.iter_lines():
                    if not line or line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        continue
                    if line.startswith("data:"):
                        yield line[5:].lstrip()
        except httpx.TimeoutException as e:
            raise AcexTimeoutError(str(e)) from e
        except httpx.ConnectError as e:
            raise AcexConnectionError(str(e)) from e

    def _handle(self, response: httpx.Response, *, raw: bool = False) -> Any:
        if response.status_code == 204:
            return None
        if response.status_code >= 400:
            self._raise_for_status(response.status_code, response.text, response.headers)
        if raw:
            return response.text
        if not response.content:
            return None
        return response.json()

    @staticmethod
    def _raise_for_status(status_code: int, body: str, headers: httpx.Headers | None = None) -> None:
        if status_code == 401 and (challenge := _key_login_challenge(headers)):
            raise AcexKeyLoginRequired(status_code, body, *challenge)
        exc_class = _STATUS_MAP.get(status_code) or (AcexServerError if status_code >= 500 else AcexHTTPError)
        raise exc_class(status_code, body)


__all__ = ["SESSION_HEADER", "RestClient", "is_session_id"]
