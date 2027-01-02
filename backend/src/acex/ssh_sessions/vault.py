"""Getting a person's key signed by Vault as that person.

ACEX has no right to sign. It logs in to Vault with the token of the person's own key login, so that Vault sees who
asks, and asks Vault to sign: what Vault signs for a person is what that person's own policy allows, and the keys a
person has registered are the only ones it signs for.
"""

import logging
import re

import httpx
from acex.settings.ssh_sessions import SshSessionSettings
from acex.ssh_sessions.errors import SshSessionError

logger = logging.getLogger("acex.ssh_sessions")

TIMEOUT = 10.0


_OCCURRED = re.compile(r"^\d+ errors? occurred:\s*", re.IGNORECASE)


def _tidy(error: str) -> str:
    """One error of Vault as a line. Vault wraps what Go joined in "1 error occurred:" and bullets."""
    lines = (line.strip().lstrip("*").strip() for line in _OCCURRED.sub("", error.strip()).splitlines())
    return "; ".join(line for line in lines if line)


def _reason(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200] or f"HTTP {response.status_code}"
    if isinstance(body, dict):
        if errors := body.get("errors"):
            return "; ".join(_tidy(str(error)) for error in errors)[:300]
        return str(body.get("error_description") or body.get("error") or f"HTTP {response.status_code}")
    return f"HTTP {response.status_code}"


def _field(response: httpx.Response, *path: str) -> str:
    """A value of Vault's answer, or a clear error where Vault answered with something else."""
    try:
        value = response.json()
        for key in path:
            value = value[key]
        if isinstance(value, str) and value:
            return value
    except (ValueError, KeyError, TypeError):
        pass
    raise SshSessionError(502, f"Vault answered without {'.'.join(path)}")


class VaultSigner:
    def __init__(self, settings: SshSessionSettings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        #: How Vault is reached; the network unless a test gives another.
        self.transport = transport

    async def sign(
        self,
        key_token: str,
        public_key: str,
        principal: str,
        target: str,
        ttl_seconds: int | None = None,
        extensions: dict[str, str] | None = None,
    ) -> str:
        """The certificate for `public_key`: one principal, the address of the device in the extension, and valid for a
        short time. The token is the one that the person's key login gave. `extensions` are added to the address, for
        a session that goes through the session proxy."""
        vault_token = await self.login(key_token)
        try:
            return await self._sign(vault_token, public_key, principal, target, ttl_seconds, extensions)
        finally:
            await self.forget(vault_token)

    def _vault(self) -> httpx.AsyncClient:
        headers = {}
        if self.settings.vault_namespace:
            headers["X-Vault-Namespace"] = self.settings.vault_namespace
        return httpx.AsyncClient(
            base_url=self.settings.vault_addr.rstrip("/"),
            verify=self.settings.vault_verify,
            timeout=TIMEOUT,
            transport=self.transport,
            headers=headers,
        )

    async def login(self, jwt: str) -> str:
        settings = self.settings
        try:
            async with self._vault() as client:
                response = await client.post(
                    f"/v1/auth/{settings.vault_login_mount}/login", json={"role": settings.vault_login_role, "jwt": jwt}
                )
        except (httpx.HTTPError, OSError) as exc:
            logger.warning(f"[ssh] Vault could not be reached to log in: {exc}")
            raise SshSessionError(502, "Vault could not be reached") from exc
        if response.status_code != 200:
            reason = _reason(response)
            logger.warning(f"[ssh] Vault refused the login ({response.status_code}): {reason}")
            raise SshSessionError(
                403 if response.status_code in (400, 403) else 502,
                f"Vault does not let you in: {reason}",
            )
        return _field(response, "auth", "client_token")

    async def _sign(
        self,
        vault_token: str,
        public_key: str,
        principal: str,
        target: str,
        ttl_seconds: int | None,
        extensions: dict[str, str] | None = None,
    ) -> str:
        settings = self.settings
        ttl = ttl_seconds or settings.certificate_ttl_seconds
        # Only these four: a person's policy may refuse any other, and Vault signs a user certificate by default.
        # A session through the proxy adds one more extension, which the role and the policy must allow.
        body = {
            "public_key": public_key,
            "valid_principals": principal,
            "ttl": f"{ttl}s",
            "extensions": {settings.target_extension: target, **(extensions or {})},
        }
        try:
            async with self._vault() as client:
                response = await client.post(
                    f"/v1/{settings.vault_sign_mount}/sign/{settings.vault_sign_role}",
                    json=body,
                    headers={"X-Vault-Token": vault_token},
                )
        except (httpx.HTTPError, OSError) as exc:
            logger.warning(f"[ssh] Vault could not be reached to sign: {exc}")
            raise SshSessionError(502, "Vault could not be reached") from exc
        if response.status_code != 200:
            reason = _reason(response)
            logger.warning(f"[ssh] Vault refused to sign ({response.status_code}): {reason}")
            message = f"Vault does not sign your key: {reason}"
            if reason == "permission denied":
                message += ". Is your key registered for you in Vault?"
            raise SshSessionError(403 if response.status_code in (400, 403) else 502, message)
        return _field(response, "data", "signed_key").strip()

    async def forget(self, vault_token: str) -> None:
        """The login was for one signing: end it, so that the token does not outlive the session it was made for."""
        try:
            async with self._vault() as client:
                await client.post("/v1/auth/token/revoke-self", headers={"X-Vault-Token": vault_token})
        except (httpx.HTTPError, OSError) as exc:
            logger.info(f"[ssh] the Vault token of a session was not revoked ({exc}); it ends by itself")
