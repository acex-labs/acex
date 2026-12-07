import httpx
import pytest
import respx
from acex_client import Acex
from acex_client.auth import NullAuthProvider
from acex_client.http import SESSION_HEADER, RestClient, is_session_id


def sent_by(rest: RestClient, url: str = "http://test/api/v1/ping") -> str | None:
    with respx.mock:
        route = respx.get(url).mock(return_value=httpx.Response(200, json={}))
        rest.request("GET", url)
    return route.calls.last.request.headers.get(SESSION_HEADER)


def rest_with(**kwargs) -> RestClient:
    return RestClient("http://test/api/v1", NullAuthProvider(), timeout=5.0, **kwargs)


def test_a_client_makes_a_session_id_and_keeps_it_for_its_lifetime():
    rest = rest_with()
    first, second = sent_by(rest), sent_by(rest)

    assert first == second == rest.session_id
    assert is_session_id(first)


def test_two_clients_have_two_sessions():
    assert rest_with().session_id != rest_with().session_id


def test_a_caller_can_give_its_own_id():
    assert sent_by(rest_with(session_id="tab-7f3a")) == "tab-7f3a"


@pytest.mark.parametrize("bad", ["", "has space", "semi;colon", "x" * 65, "å"])
def test_an_id_the_api_would_not_accept_is_refused_when_given(bad):
    with pytest.raises(ValueError):
        rest_with(session_id=bad)


def test_a_function_is_asked_on_every_call_and_nothing_is_sent_without_an_answer():
    answers = iter(["alice-session", None, "not valid!"])
    rest = rest_with(session_id=lambda: next(answers))

    assert sent_by(rest) == "alice-session"
    assert sent_by(rest) is None
    assert sent_by(rest) is None


def test_the_id_goes_to_the_api_and_not_to_another_host_a_redirect_leads_to():
    rest = rest_with(session_id="tab-7f3a")
    with respx.mock:
        respx.get("http://test/api/v1/go").mock(
            return_value=httpx.Response(302, headers={"Location": "http://elsewhere.example/landing"})
        )
        landing = respx.get("http://elsewhere.example/landing").mock(return_value=httpx.Response(200, json={}))
        rest.request("GET", "/go")

    assert SESSION_HEADER not in landing.calls.last.request.headers


def test_acex_passes_it_on_and_shows_it(monkeypatch):
    with respx.mock:
        respx.get("http://test/api/v1/ai_ops/ai/ask/").mock(return_value=httpx.Response(404))
        client = Acex("http://test", auth=NullAuthProvider(), session_id="script-1")
        assert client.session_id == "script-1"
        assert Acex("http://test", auth=NullAuthProvider()).session_id.startswith("c-")
