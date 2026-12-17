import httpx
from acex_client import Acex, AcexConnectionError, AcexTimeoutError

from acex_cli.errors import CliError


def _innermost_exception_message(exc: Exception) -> str:
    cause = exc
    while getattr(cause, "__cause__", None):
        cause = cause.__cause__
    return str(cause)


def get_sdk(context):
    if not context:
        raise CliError("No active context. Add one with 'acex context add' or choose one with 'acex context use'.")
    url = context.get("url")
    if not url:
        raise CliError("The active context has no url. Set it with 'acex context add'.")

    verify = context.get("verify_ssl", True)
    # The client reads the login settings from the server before it has a way to wrap what goes wrong.
    try:
        return Acex(base_url=f"{url}/", verify=verify)
    except httpx.TimeoutException as error:
        raise AcexTimeoutError(str(error)) from error
    except httpx.TransportError as error:
        raise AcexConnectionError(str(error)) from error
