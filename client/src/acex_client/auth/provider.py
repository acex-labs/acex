from abc import ABC, abstractmethod

from acex_client.exceptions import AcexError


class AuthProvider(ABC):
    @abstractmethod
    def get_token(self) -> str:
        """Return a valid Bearer token, refreshing if necessary."""
        ...

    def key_login(self, issuer_url: str, client_id: str, max_age: int | None) -> str:
        """Log the person in a second time, with their security key, at the identity provider `issuer_url` with the
        client `client_id` and a login no older than `max_age` seconds, and return the access token of that login.
        It is not kept: it is only sent along with the request that asked for it. Only a login by a person can do it."""
        raise AcexError("This way of logging in cannot make a person log in with a security key")


class NullAuthProvider(AuthProvider):
    """No-op auth provider for backends with auth disabled.

    Returns an empty token; `_BearerAuth` in RestClient skips the
    Authorization header when the token is empty.
    """

    def get_token(self) -> str:
        return ""


__all__ = ["AuthProvider", "NullAuthProvider"]
