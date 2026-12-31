"""A session needs proof that the person just used their security key. The tenant token cannot show it, because the
key step is made at another identity provider, so the person logs in there a second time, with a client that always
asks for the key, and the token of that login travels next to the first, in a header.

ACEX checks that the second token is what the key login makes: issued by that provider, for that client (audience and
authorized party, so that a token of any other client of the provider is refused), made just now, and for the same
person as the first token. Vault checks the signature and the audience again when ACEX logs in with the token, but it
does not look at when the person logged in, so that is checked here.
"""

import asyncio
import logging
import time

import httpx
from acex.settings.ssh_sessions import SshSessionSettings
from acex.ssh_sessions.errors import SshSessionError
from jose import jwt
from jose.exceptions import ExpiredSignatureError, JWTError

logger = logging.getLogger("acex.ssh_sessions")

HEADER = "X-Acex-Key-Token"
ERROR = "key_login_required"
ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"]
TIMEOUT = 10.0
#: How long the keys of the provider are kept before they are fetched again, and how much a clock may differ.
KEYS_TTL = 3600.0
#: The keys are not fetched again sooner than this because a token did not match them, so that a stream of bad
#: tokens does not become a stream of calls to the provider.
MIN_REFETCH = 30.0
CLOCK_SKEW = 60


def challenge(settings: SshSessionSettings, why: str) -> SshSessionError:
    """401 that tells the client where and how to make the key login: the provider, the client and how fresh."""
    parameters = [
        f'error="{ERROR}"',
        f'error_description="{why}"',
        f'key_issuer="{settings.key_issuer_url}"',
        f'key_client_id="{settings.key_client_id}"',
        f'max_age="{settings.key_max_age_seconds}"',
    ]
    return SshSessionError(
        401,
        f"A new login with a security key is needed: {why}",
        {"WWW-Authenticate": "Bearer " + ", ".join(parameters)},
    )


def _email(claims: dict) -> str:
    value = claims.get("email")
    return value.strip().casefold() if isinstance(value, str) else ""


class KeyStep:
    def __init__(self, settings: SshSessionSettings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        #: How the provider is reached; the network unless a test gives another.
        self.transport = transport
        self._keys: dict | None = None
        self._keys_at = 0.0
        self._lock = asyncio.Lock()

    async def verify(self, token: str | None, person: dict, now: float | None = None) -> dict:
        """The claims of the key token, if it proves that `person` (the claims of their ACEX token) just used their
        security key. Otherwise a 401 that makes the client log in again, or a 403 for another person's login."""
        settings = self.settings
        if not token:
            raise challenge(settings, "the request holds no key login")
        claims = await self._decode(token)

        if claims.get("azp") != settings.key_client_id:
            raise challenge(settings, "the key login was not made with the client for it")
        auth_time = claims.get("auth_time")
        if isinstance(auth_time, bool) or not isinstance(auth_time, (int, float)):
            raise challenge(settings, "the key login does not say when it was made")
        moment = time.time() if now is None else now
        if moment - auth_time > settings.key_max_age_seconds:
            raise challenge(settings, "the key login is too old")
        if auth_time - moment > CLOCK_SKEW:
            raise challenge(settings, "the key login was made in the future")

        email = _email(claims)
        if not email:
            raise SshSessionError(403, "The key login does not say who you are: its token has no email")
        if settings.key_require_verified_email and claims.get("email_verified") is not True:
            raise SshSessionError(403, "The email of the key login is not verified")
        if email != _email(person):
            raise SshSessionError(
                403, "The key login is made by another person than the one who called ACEX: log in as the same person"
            )
        return claims

    async def _decode(self, token: str) -> dict:
        settings = self.settings
        for refresh in (False, True):
            keys = await self._get_keys(refresh)
            try:
                return jwt.decode(
                    token,
                    keys,
                    algorithms=ALGORITHMS,
                    audience=settings.key_client_id,
                    issuer=settings.key_issuer_url.rstrip("/"),
                )
            except ExpiredSignatureError as exc:
                raise challenge(settings, "the key login has expired") from exc
            except JWTError as exc:
                if refresh or "audience" in str(exc).lower() or "issuer" in str(exc).lower():
                    logger.info(f"[ssh] a key token was refused: {exc}")
                    raise challenge(settings, "the key token is not valid for this installation") from exc
                # a key the provider has changed since: fetch the keys once more before refusing
        raise AssertionError("unreachable")  # pragma: no cover

    async def _get_keys(self, refresh: bool) -> dict:
        async with self._lock:
            age = time.monotonic() - self._keys_at
            if self._keys is not None and (not refresh and age <= KEYS_TTL or refresh and age < MIN_REFETCH):
                return self._keys
            try:
                self._keys = await self._fetch_keys()
                self._keys_at = time.monotonic()
            except (httpx.HTTPError, OSError, ValueError, KeyError) as exc:
                logger.warning(f"[ssh] the keys of the key login provider could not be fetched: {exc}")
                if self._keys is None:
                    raise SshSessionError(
                        502, "The identity provider of the key login could not be reached to check the token"
                    ) from exc
            return self._keys

    async def _fetch_keys(self) -> dict:
        settings = self.settings
        base = settings.key_issuer_url.rstrip("/")
        async with httpx.AsyncClient(
            verify=settings.key_issuer_verify, timeout=TIMEOUT, transport=self.transport
        ) as client:
            discovery = await client.get(f"{base}/.well-known/openid-configuration")
            discovery.raise_for_status()
            keys = await client.get(discovery.json()["jwks_uri"])
            keys.raise_for_status()
            return keys.json()
