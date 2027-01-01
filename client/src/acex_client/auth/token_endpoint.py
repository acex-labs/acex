import time
from abc import abstractmethod

import httpx

from .provider import AuthProvider


class TokenEndpointAuth(AuthProvider):
    """A service account's login at the identity provider's token endpoint (the client credentials grant). How the
    client proves who it is differs between the subclasses: `_client_fields` gives the form fields that do it."""

    def __init__(self, client_id: str, issuer_url: str, verify_ssl: bool):
        self._client_id = client_id
        self.verify = verify_ssl
        self._token_url = self._discover_token_url(issuer_url)
        self._token: str | None = None
        self._expires_at: float = 0

    def get_token(self) -> str:
        if self._token and time.time() < self._expires_at - 30:
            return self._token
        self._fetch_token()
        return self._token

    @abstractmethod
    def _client_fields(self) -> dict[str, str]:
        """The form fields that prove who the client is, made fresh for each request to the token endpoint."""

    def _fetch_token(self) -> None:
        resp = httpx.post(
            self._token_url,
            data={"grant_type": "client_credentials", **self._client_fields()},
            verify=self.verify,
        )
        _raise_if_refused(resp)
        data = resp.json()
        self._token = data["access_token"]
        self._expires_at = time.time() + data.get("expires_in", 300)

    def _discover_token_url(self, issuer_url: str) -> str:
        url = issuer_url.rstrip("/") + "/.well-known/openid-configuration"
        resp = httpx.get(url, verify=self.verify)
        resp.raise_for_status()
        return resp.json()["token_endpoint"]


def _raise_if_refused(resp: httpx.Response) -> None:
    """Like `raise_for_status`, with what the identity provider said: that is what tells a wrong secret from an
    unknown key or a clock that is off."""
    if resp.is_success:
        return
    try:
        body = resp.json()
        detail = ": ".join(str(body[k]) for k in ("error", "error_description") if body.get(k))
    except (ValueError, AttributeError, TypeError):
        detail = resp.text[:200]
    raise httpx.HTTPStatusError(
        f"The identity provider refused the login ({resp.status_code}){': ' + detail if detail else ''}",
        request=resp.request,
        response=resp,
    )


__all__ = ["TokenEndpointAuth"]
