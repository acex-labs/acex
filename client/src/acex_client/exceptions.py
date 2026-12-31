class AcexError(Exception):
    """Base class for all acex-client errors."""


class AcexHTTPError(AcexError):
    """Base class for HTTP errors returned by the backend."""

    def __init__(self, status_code: int, body: str, message: str | None = None):
        self.status_code = status_code
        self.body = body
        self.message = message or f"HTTP {status_code}"
        super().__init__(self.message)

    def __str__(self) -> str:
        return f"{self.message}: {self.body}"


class AcexNotFoundError(AcexHTTPError):
    """Resource was not found (HTTP 404)."""


class AcexAuthError(AcexHTTPError):
    """Authentication failed (HTTP 401)."""


class AcexKeyLoginRequired(AcexAuthError):
    """The API wants a second login of the person, made just now with their security key (HTTP 401 with the
    challenge `key_login_required`), and says where: the identity provider (`issuer_url`), the client of the login
    (`client_id`) and how old the login may be (`max_age`, seconds)."""

    def __init__(self, status_code: int, body: str, issuer_url: str, client_id: str, max_age: int | None):
        super().__init__(status_code, body)
        self.issuer_url = issuer_url
        self.client_id = client_id
        self.max_age = max_age


class AcexPermissionError(AcexHTTPError):
    """Permission denied (HTTP 403)."""


class AcexConflictError(AcexHTTPError):
    """The request does not fit the resource's current state (HTTP 409)."""


class AcexValidationError(AcexHTTPError):
    """Backend rejected the request payload (HTTP 422)."""


class AcexServerError(AcexHTTPError):
    """Backend server error (HTTP 5xx)."""


class AcexTimeoutError(AcexError):
    """Request timed out."""


class AcexConnectionError(AcexError):
    """Failed to connect to the backend."""


class AcexNedInstallError(AcexError):
    """A NED wheel could not be installed into the running environment."""


class AcexNedIncompatibleError(AcexNedInstallError):
    """The running process cannot use a NED: it declares an interface the process cannot run, so it is
    not installed, or the installed code cannot be loaded."""


__all__ = [
    "AcexError",
    "AcexHTTPError",
    "AcexNotFoundError",
    "AcexAuthError",
    "AcexKeyLoginRequired",
    "AcexPermissionError",
    "AcexConflictError",
    "AcexValidationError",
    "AcexServerError",
    "AcexTimeoutError",
    "AcexConnectionError",
    "AcexNedInstallError",
    "AcexNedIncompatibleError",
]
