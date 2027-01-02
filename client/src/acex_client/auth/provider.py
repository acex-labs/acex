from abc import ABC, abstractmethod


class AuthProvider(ABC):
    @abstractmethod
    def get_token(self) -> str:
        """Return a valid Bearer token, refreshing if necessary."""
        ...


class NullAuthProvider(AuthProvider):
    """No-op auth provider for backends with auth disabled.

    Returns an empty token; `_BearerAuth` in RestClient skips the
    Authorization header when the token is empty.
    """

    def get_token(self) -> str:
        return ""


class BearerTokenAuth(AuthProvider):
    """A token someone else got, such as an AI agent's for one step of its run: used as it is, never refreshed."""

    def __init__(self, token: str):
        self._token = token

    def get_token(self) -> str:
        return self._token


__all__ = ["AuthProvider", "BearerTokenAuth", "NullAuthProvider"]
