"""Opening an SSH session: the API asks for a second login of the person, made just now with their security key, and
the client makes the person log in, once, and asks again with the token of that login."""

import base64
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from acex_client import AcexAuthError, AcexError, AcexKeyLoginRequired
from acex_client.auth import NullAuthProvider
from acex_client.auth.authorization_code import AuthorizationCodeAuth
from acex_client.auth.provider import AuthProvider
from acex_client.http import RestClient
from acex_client.resources.inventory.node_instances import NodeInstances

URL = "http://test/api/v1/inventory/node_instances/7/ssh_sessions"
KEY = "ssh-ed25519 " + base64.b64encode(b"a key").decode() + " alice@laptop"
CHALLENGE = (
    'Bearer error="key_login_required", error_description="the key login is too old", '
    'key_issuer="http://keys/realms/keys", key_client_id="ssh-key-login", max_age="300"'
)
SESSION = {
    "session_id": "a" * 32,
    "agent_id": "site-a",
    "broker": "broker.example:2222",
    "broker_host_key": "ssh-ed25519 AAAAbroker",
    "certificate": "ssh-ed25519-cert-v01@openssh.com AAAA",
    "expires_at": "2026-12-30T12:10:00Z",
    "mode": "tunnel",
    "proxy_host_key": None,
}


class Provider(AuthProvider):
    def __init__(self):
        self.logged_in: list[tuple[str, str, int | None]] = []

    def get_token(self) -> str:
        return "person"

    def key_login(self, issuer_url, client_id, max_age):
        self.logged_in.append((issuer_url, client_id, max_age))
        return "key-token"


def nodes(provider: AuthProvider) -> NodeInstances:
    return NodeInstances(RestClient("http://test/api/v1", provider, timeout=5.0))


def challenged() -> httpx.Response:
    return httpx.Response(401, json={"detail": "A key login is needed"}, headers={"WWW-Authenticate": CHALLENGE})


@respx.mock
def test_gives_the_session_the_api_made():
    route = respx.post(URL).mock(return_value=httpx.Response(201, json=SESSION))
    session = nodes(Provider()).open_ssh_session(7, KEY)
    assert session.broker == "broker.example:2222"
    assert session.certificate.startswith("ssh-ed25519-cert-v01")
    assert route.calls.last.request.content == b'{"public_key":"' + KEY.encode() + b'","mode":"auto"}'
    assert "X-Acex-Key-Token" not in route.calls.last.request.headers


@respx.mock
def test_makes_the_person_log_in_where_the_challenge_says_and_asks_again_with_that_token():
    provider = Provider()
    route = respx.post(URL).mock(side_effect=[challenged(), httpx.Response(201, json=SESSION)])
    assert nodes(provider).open_ssh_session(7, KEY).session_id == "a" * 32
    assert provider.logged_in == [("http://keys/realms/keys", "ssh-key-login", 300)]
    first, second = (call.request for call in route.calls)
    assert "X-Acex-Key-Token" not in first.headers
    assert second.headers["X-Acex-Key-Token"] == "key-token"
    assert second.headers["Authorization"] == "Bearer person"


@respx.mock
def test_asks_only_once_if_the_new_login_is_not_enough_either():
    provider = Provider()
    respx.post(URL).mock(side_effect=[challenged(), challenged()])
    with pytest.raises(AcexKeyLoginRequired):
        nodes(provider).open_ssh_session(7, KEY)
    assert len(provider.logged_in) == 1


@respx.mock
def test_tells_a_challenge_from_any_other_401():
    respx.post(URL).mock(
        return_value=httpx.Response(401, json={"detail": "Not authenticated"}, headers={"WWW-Authenticate": "Bearer"})
    )
    with pytest.raises(AcexAuthError) as raised:
        nodes(Provider()).open_ssh_session(7, KEY)
    assert not isinstance(raised.value, AcexKeyLoginRequired)


@respx.mock
def test_does_not_take_a_challenge_that_does_not_say_where_to_log_in():
    respx.post(URL).mock(
        return_value=httpx.Response(
            401, json={"detail": "x"}, headers={"WWW-Authenticate": 'Bearer error="key_login_required"'}
        )
    )
    with pytest.raises(AcexAuthError) as raised:
        nodes(Provider()).open_ssh_session(7, KEY)
    assert not isinstance(raised.value, AcexKeyLoginRequired)


@respx.mock
def test_reads_where_to_log_in_and_how_old_the_login_may_be():
    respx.post(URL).mock(return_value=challenged())
    with pytest.raises(AcexKeyLoginRequired) as raised:
        RestClient("http://test/api/v1", NullAuthProvider(), timeout=5.0).request("POST", URL, json={})
    assert (raised.value.issuer_url, raised.value.client_id, raised.value.max_age) == (
        "http://keys/realms/keys",
        "ssh-key-login",
        300,
    )
    assert isinstance(raised.value, AcexAuthError)


@respx.mock
def test_says_what_the_api_wanted_when_the_way_of_logging_in_cannot_log_in_with_a_key():
    respx.post(URL).mock(return_value=challenged())
    with pytest.raises(AcexKeyLoginRequired, match="A key login is needed"):
        nodes(NullAuthProvider()).open_ssh_session(7, KEY)


def test_a_way_of_logging_in_that_has_no_person_says_it_cannot_log_in_with_a_key():
    with pytest.raises(AcexError, match="cannot make a person log in with a security key"):
        NullAuthProvider().key_login("http://keys/realms/keys", "ssh-key-login", 300)


def discovery(issuer: str = "http://keys/realms/keys"):
    return respx.get(f"{issuer}/.well-known/openid-configuration").mock(
        return_value=httpx.Response(
            200,
            json={"authorization_endpoint": "http://keys/auth", "token_endpoint": "http://keys/token"},
        )
    )


@respx.mock
def test_the_browser_login_asks_for_a_new_login_at_the_provider_of_the_challenge(monkeypatch, tmp_path):
    from acex_client.auth import token_store

    monkeypatch.setattr(token_store, "_STORE_PATH", tmp_path / "token.json")
    respx.get("http://idp/realms/acex/.well-known/openid-configuration").mock(
        return_value=httpx.Response(
            200,
            json={"authorization_endpoint": "http://idp/auth", "token_endpoint": "http://idp/token"},
        )
    )
    discovery()
    token = respx.post("http://keys/token").mock(
        return_value=httpx.Response(200, json={"access_token": "key-token", "expires_in": 300})
    )
    seen = []
    monkeypatch.setattr(
        AuthorizationCodeAuth, "_wait_for_callback", staticmethod(lambda url: seen.append(url) or "code")
    )

    auth = AuthorizationCodeAuth("acex-cli", "http://idp/realms/acex")
    assert auth.key_login("http://keys/realms/keys", "ssh-key-login", 300) == "key-token"

    url = urlparse(seen[0])
    assert f"{url.scheme}://{url.netloc}{url.path}" == "http://keys/auth"
    query = parse_qs(url.query)
    assert query["client_id"] == ["ssh-key-login"]
    assert query["prompt"] == ["login"]
    assert query["max_age"] == ["300"]
    assert query["scope"] == ["openid email"]
    assert query["redirect_uri"] == ["http://localhost:9876/callback"]
    assert query["code_challenge_method"] == ["S256"]
    assert b"client_id=ssh-key-login" in token.calls.last.request.content
    assert token_store.load() is None


@respx.mock
def test_the_browser_login_says_when_the_provider_of_the_key_login_does_not_answer(monkeypatch, tmp_path):
    from acex_client.auth import token_store

    monkeypatch.setattr(token_store, "_STORE_PATH", tmp_path / "token.json")
    respx.get("http://idp/realms/acex/.well-known/openid-configuration").mock(
        return_value=httpx.Response(
            200,
            json={"authorization_endpoint": "http://idp/auth", "token_endpoint": "http://idp/token"},
        )
    )
    respx.get("http://keys/realms/keys/.well-known/openid-configuration").mock(return_value=httpx.Response(404))

    auth = AuthorizationCodeAuth("acex-cli", "http://idp/realms/acex")
    with pytest.raises(AcexError, match="did not work"):
        auth.key_login("http://keys/realms/keys", "ssh-key-login", 300)


@respx.mock
def test_asks_for_the_mode_the_person_wants():
    route = respx.post(URL).mock(return_value=httpx.Response(201, json={**SESSION, "mode": "proxy"}))
    session = nodes(Provider()).open_ssh_session(7, KEY, mode="proxy")
    assert session.mode == "proxy"
    assert b'"mode":"proxy"' in route.calls.last.request.content


def test_does_not_send_the_key_token_to_another_host_a_redirect_leads_to():
    with respx.mock:
        respx.post(URL).mock(
            side_effect=[
                httpx.Response(401, headers={"WWW-Authenticate": CHALLENGE}),
                httpx.Response(307, headers={"Location": "http://elsewhere.example/landing"}),
            ]
        )
        landing = respx.post("http://elsewhere.example/landing").mock(return_value=httpx.Response(201, json=SESSION))
        nodes(Provider()).open_ssh_session(7, KEY)

    sent = landing.calls.last.request.headers
    assert "x-acex-key-token" not in sent
    assert "authorization" not in sent


def test_sends_the_key_token_to_the_api():
    with respx.mock:
        route = respx.post(URL).mock(
            side_effect=[
                httpx.Response(401, headers={"WWW-Authenticate": CHALLENGE}),
                httpx.Response(201, json=SESSION),
            ]
        )
        nodes(Provider()).open_ssh_session(7, KEY)

    assert route.calls.last.request.headers["x-acex-key-token"] == "key-token"
