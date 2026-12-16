"""What the person at the terminal sees when the API or the setup says no."""

import httpx
import pytest
from acex_cli import sdk
from acex_cli.errors import CliError, explain
from acex_cli.main import AcexTyper
from acex_cli.sdk import get_sdk
from acex_client import (
    AcexAuthError,
    AcexConnectionError,
    AcexNotFoundError,
    AcexPermissionError,
    AcexServerError,
    AcexTimeoutError,
    AcexValidationError,
)
from acex_client.exceptions import AcexConflictError


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (AcexConnectionError("refused"), "Could not reach https://acex.example. Check the address"),
        (
            AcexConnectionError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
            "The certificate of https://acex.example is not trusted here. Set SSL_CERT_FILE",
        ),
        (AcexTimeoutError("slow"), "The server did not answer in time."),
        (AcexAuthError(401, ""), "You are not signed in, or the login has run out (HTTP 401)."),
        (AcexPermissionError(403, '{"detail": "Requires acex:node:read"}'), "(HTTP 403): Requires acex:node:read"),
        (AcexNotFoundError(404, '{"detail": "Node instance 9 not found"}'), "Not found: Node instance 9 not found"),
        (AcexConflictError(409, '{"detail": "Already assigned"}'), "(HTTP 409): Already assigned"),
        (AcexValidationError(422, "not json at all"), "(HTTP 422): not json at all"),
        (AcexServerError(500, "Internal Server Error"), "The server failed (HTTP 500): Internal Server Error"),
    ],
)
def test_explain_says_what_went_wrong(error, said):
    assert said in explain(error, "https://acex.example")


def test_explain_cuts_a_long_answer():
    assert len(explain(AcexServerError(500, "x" * 5000))) < 400


def test_explain_does_not_hide_an_error_that_is_not_from_the_client():
    with pytest.raises(ZeroDivisionError):
        explain(ZeroDivisionError())


def test_a_missing_context_says_how_to_add_one():
    with pytest.raises(CliError, match="acex context add"):
        get_sdk(None)


def test_an_error_from_the_api_is_one_line_on_stderr_and_exit_code_1(capsys):
    app = AcexTyper()

    @app.command()
    def fail():
        raise AcexNotFoundError(404, '{"detail": "Node instance 9 not found"}')

    @app.command()
    def other():
        pass

    with pytest.raises(SystemExit) as exit_:
        app(["fail"])

    assert exit_.value.code == 1
    seen = capsys.readouterr()
    assert seen.err.strip() == "Not found: Node instance 9 not found"
    assert "Traceback" not in seen.err and seen.out == ""


@pytest.mark.parametrize(
    ("raised", "becomes"),
    [(httpx.ConnectError("refused"), AcexConnectionError), (httpx.ReadTimeout("slow"), AcexTimeoutError)],
)
def test_a_server_that_does_not_answer_the_login_question_is_an_error_the_cli_explains(monkeypatch, raised, becomes):
    def unreachable(**kwargs):
        raise raised

    monkeypatch.setattr(sdk, "Acex", unreachable)

    with pytest.raises(becomes):
        sdk.get_sdk({"url": "https://acex.example"})
