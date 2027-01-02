import json

from acex_client import (
    AcexAuthError,
    AcexConnectionError,
    AcexError,
    AcexHTTPError,
    AcexNotFoundError,
    AcexPermissionError,
    AcexServerError,
    AcexTimeoutError,
    AcexValidationError,
)
from acex_client.exceptions import AcexConflictError, AcexKeyLoginRequired


class CliError(Exception):
    """A problem the person at the terminal can fix, such as no context being chosen."""


def _detail(error: AcexHTTPError) -> str:
    try:
        said = json.loads(error.body).get("detail")
    except (ValueError, AttributeError):
        said = None
    return str(said if said else error.body).strip()[:300]


def explain(error: Exception, url: str | None = None) -> str:
    """What went wrong, in a sentence that says what to do about it, for an error from the client."""
    if isinstance(error, CliError):
        return str(error)
    if isinstance(error, AcexConnectionError):
        # A certificate from an authority of one's own reads as a server that is down unless it is named.
        if "CERTIFICATE_VERIFY_FAILED" in str(error):
            return (
                f"The certificate of {url or 'the server'} is not trusted here. "
                "Set SSL_CERT_FILE to the certificate of the authority that signed it."
            )
        return (
            f"Could not reach {url or 'the server'}. Check the address (acex context show) and that the server is up."
        )
    if isinstance(error, AcexTimeoutError):
        return "The server did not answer in time."
    if isinstance(error, AcexKeyLoginRequired):
        return (
            f"A login with your security key is needed for this, and it did not come through: {_detail(error)} "
            "Run the command again and log in with your security key when the browser opens."
        )
    if isinstance(error, AcexAuthError):
        return "You are not signed in, or the login has run out (HTTP 401). Run the command again to sign in."
    if isinstance(error, AcexPermissionError):
        return f"You are not allowed to do that (HTTP 403): {_detail(error)}"
    if isinstance(error, AcexNotFoundError):
        return f"Not found: {_detail(error)}"
    if isinstance(error, AcexConflictError):
        return f"Refused, it does not fit the current state (HTTP 409): {_detail(error)}"
    if isinstance(error, AcexValidationError):
        return f"The server did not accept the request (HTTP 422): {_detail(error)}"
    if isinstance(error, AcexServerError):
        return f"The server failed (HTTP {error.status_code}): {_detail(error)}"
    if isinstance(error, AcexError):
        return str(error)
    raise error
