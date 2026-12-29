"""The assistant acts on the caller's behalf as itself, never with the caller's own token.

With OIDC on, the caller's token is exchanged (RFC 8693) for one of the assistant's client before the assistant calls
ACEX through MCP. That token names the same person, `azp` names the assistant, and it holds what the identity provider
lets the assistant have of the person's roles, so the identity provider decides what the assistant may do and the audit
log says it was the assistant. Without OIDC (dev mode) there is no token to exchange.
"""

import asyncio
import logging

import httpx
from acex.api import auth
from acex.settings.ai_ops import TokenExchange

logger = logging.getLogger(__name__)


class DelegationError(Exception):
    """The assistant cannot act for the caller. `status` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Delegation:
    GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
    ACCESS_TOKEN = "urn:ietf:params:oauth:token-type:access_token"
    TIMEOUT = 10.0

    def __init__(self, settings: TokenExchange | None, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        #: How the identity provider is reached; the network unless a test gives another.
        self.transport = transport

    async def token_for(self, access_token: str | None) -> str | None:
        """The token the assistant calls ACEX with on behalf of the caller of `access_token`."""
        if auth.OIDC_ISSUER_URL is None:
            return access_token
        if self.settings is None:
            raise DelegationError(
                503,
                "The AI assistant needs a client to exchange tokens with: set ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_ID "
                "and ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_SECRET",
            )
        if not access_token:
            raise DelegationError(401, "Not authenticated")
        try:
            endpoint = await asyncio.to_thread(auth.token_endpoint)
            async with httpx.AsyncClient(
                verify=auth.verifies_ssl(), timeout=self.TIMEOUT, transport=self.transport
            ) as client:
                response = await client.post(
                    endpoint,
                    data={
                        "grant_type": self.GRANT,
                        "subject_token": access_token,
                        "subject_token_type": self.ACCESS_TOKEN,
                        "requested_token_type": self.ACCESS_TOKEN,
                    },
                    auth=(self.settings.client_id, self.settings.client_secret),
                )
        except (httpx.HTTPError, OSError, RuntimeError) as exc:
            logger.warning(f"[AI] token exchange could not reach the identity provider: {exc}")
            raise DelegationError(502, "The identity provider could not be reached to let the assistant act") from exc
        if response.status_code != 200:
            reason = self.reason_of(response)
            logger.warning(f"[AI] the identity provider refused the token exchange ({response.status_code}): {reason}")
            if response.status_code == 401:
                raise DelegationError(
                    502,
                    f"The identity provider refused the assistant's own client ({reason}): check "
                    "ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_ID and ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_SECRET",
                )
            if self.login_ended(response):
                raise DelegationError(401, "Your session at the identity provider has ended: log in again.")
            status = 403 if response.status_code in (400, 403) else 502
            raise DelegationError(status, f"The identity provider does not let the assistant act for you: {reason}")
        return response.json()["access_token"]

    @staticmethod
    def login_ended(response: httpx.Response) -> bool:
        """Whether the identity provider refused the caller's own token, though the API still accepts it: the session
        behind it has ended (idle or logged out), which the API cannot tell from the token. The caller has to log in
        again."""
        if response.status_code != 400:
            return False
        try:
            body = response.json()
        except ValueError:
            return False
        return body.get("error") == "invalid_grant" or "invalid token" in str(body.get("error_description", "")).lower()

    @staticmethod
    def reason_of(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return response.text[:200] or f"HTTP {response.status_code}"
        return body.get("error_description") or body.get("error") or f"HTTP {response.status_code}"
