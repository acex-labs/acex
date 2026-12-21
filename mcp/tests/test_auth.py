"""Token pass-through and the refusal to start without knowing the auth rules."""

import asyncio

import httpx
import pytest
from acex_client.http import _BearerAuth
from acex_mcp import auth as auth_module
from acex_mcp.backend import _ContextTokenAuth, set_caller_token


def _header_for(token: str | None) -> str | None:
    """The Authorization header acex_client would actually send."""
    set_caller_token(token)
    flow = _BearerAuth(_ContextTokenAuth()).auth_flow(httpx.Request("GET", "http://backend/api/v1/anything"))
    return next(flow).headers.get("Authorization")


def test_callers_token_is_forwarded():
    assert _header_for("caller-jwt") == "Bearer caller-jwt"


def test_no_token_sends_no_header():
    """With auth disabled there is no token, and an empty bearer header would
    be rejected outright rather than treated as anonymous."""
    assert _header_for(None) is None


async def test_concurrent_callers_do_not_share_a_token():
    """The reason the token lives in a ContextVar rather than on the client:
    one shared client would send whichever token was set last to everyone."""

    async def seen_by(token: str) -> str | None:
        set_caller_token(token)
        await asyncio.sleep(0)  # force interleaving
        return _ContextTokenAuth().get_token()

    first, second = await asyncio.gather(seen_by("alice-jwt"), seen_by("bob-jwt"))
    assert first == "alice-jwt"
    assert second == "bob-jwt"


def test_stdio_has_no_inbound_auth():
    """Over a pipe from a process the user launched there is no request to
    authenticate; the client authenticates as the user itself instead."""
    assert auth_module.settings.is_stdio
    assert auth_module.build_auth() is None


def test_unreachable_backend_refuses_to_start(monkeypatch):
    """Never silently serve unauthenticated because the backend was down when
    we asked whether authentication is required."""
    monkeypatch.setattr(auth_module.settings, "transport", "http")
    monkeypatch.setattr(auth_module.settings, "api_url", "http://127.0.0.1:1")
    with pytest.raises(auth_module.AuthUnavailableError):
        auth_module.build_auth()


def test_auth_disabled_backend_serves_without_auth(monkeypatch):
    monkeypatch.setattr(auth_module.settings, "transport", "http")

    def fake_get(url, **kwargs):
        return httpx.Response(200, json={"enabled": False}, request=httpx.Request("GET", url))

    monkeypatch.setattr(auth_module.httpx, "get", fake_get)
    assert auth_module.build_auth() is None


def _session_sent_for(session_id: str | None) -> str | None:
    """The X-ACEX-Session header acex_client would actually send as the HTTP-mode client is built."""
    from acex_client.http import RestClient
    from acex_mcp.backend import caller_session, set_caller_session

    set_caller_session(session_id)
    rest = RestClient("http://backend/api/v1", _ContextTokenAuth(), session_id=caller_session)
    try:
        return rest.session_id
    finally:
        rest.close()


def test_the_session_of_the_caller_is_forwarded_and_none_is_sent_without_one():
    assert _session_sent_for("tab-7f3a") == "tab-7f3a"
    assert _session_sent_for(None) is None


async def test_concurrent_callers_do_not_share_a_session():
    from acex_mcp.backend import caller_session, set_caller_session

    async def seen_by(session_id: str) -> str | None:
        set_caller_session(session_id)
        await asyncio.sleep(0)
        return caller_session()

    first, second = await asyncio.gather(seen_by("alice-tab"), seen_by("bob-tab"))
    assert (first, second) == ("alice-tab", "bob-tab")


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"x-acex-session": "tab-7f3a", "mcp-session-id": "abc123"}, "tab-7f3a"),
        ({"mcp-session-id": "0f8fad5b-d9cb-469f-a165-70867728950e"}, "mcp-0f8fad5b-d9cb-469f-a165-70867728950e"),
        ({"x-acex-session": "bad id!", "mcp-session-id": "abc123"}, "mcp-abc123"),
        ({"x-acex-session": "bad id!"}, None),
        ({}, None),
    ],
)
def test_the_session_comes_from_the_header_the_caller_sent_or_from_the_mcp_session(monkeypatch, headers, expected):
    from acex_mcp import middleware

    monkeypatch.setattr(middleware, "get_http_headers", lambda include_all=False: headers)
    assert middleware.session_of_request() == expected


ISSUER = "https://keycloak.example/realms/acex"


@pytest.fixture
def backend_with_auth(monkeypatch):
    """A backend that reports OIDC on, and an issuer whose keys are not fetched."""
    monkeypatch.setattr(auth_module.settings, "transport", "http")

    def fake_get(url, **kwargs):
        body = {"enabled": True, "authority": ISSUER, "client_id": "acex"}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(auth_module.httpx, "get", fake_get)
    monkeypatch.setattr(auth_module, "_discover", lambda authority: f"{authority}/protocol/openid-connect/certs")


def test_without_a_public_url_clients_bring_their_own_token(backend_with_auth, monkeypatch):
    monkeypatch.setattr(auth_module.settings, "public_url", None)
    built = auth_module.build_auth()
    assert isinstance(built, auth_module.JWTVerifier)


def test_with_a_public_url_clients_are_told_where_to_log_in(backend_with_auth, monkeypatch):
    from fastmcp import FastMCP
    from starlette.testclient import TestClient

    monkeypatch.setattr(auth_module.settings, "public_url", "https://mcp.example.com")
    built = auth_module.build_auth()
    assert isinstance(built, auth_module.RemoteAuthProvider)

    app = FastMCP("ACE-X", auth=built).http_app(path="/mcp")
    with TestClient(app) as client:
        metadata = client.get("/.well-known/oauth-protected-resource/mcp")
        assert metadata.status_code == 200
        assert metadata.json()["resource"] == "https://mcp.example.com/mcp"
        assert metadata.json()["authorization_servers"] == [f"{ISSUER}"]
        refused = client.post("/mcp", json={})
        assert refused.status_code == 401
        assert "oauth-protected-resource" in refused.headers["www-authenticate"]
