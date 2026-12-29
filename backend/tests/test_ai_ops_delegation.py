"""The assistant acts for the caller as itself: with OIDC on, the caller's token is exchanged for one of the
assistant's client (RFC 8693) before the assistant calls ACEX, so that the identity provider decides what it may do."""

from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from acex.ai_ops.delegation import Delegation, DelegationError
from acex.api import auth
from acex.api.routers import ai_ops as ai_ops_router
from acex.settings.ai_ops import TokenExchange
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.anyio

ISSUER = "https://keycloak.example/realms/acex"
ENDPOINT = f"{ISSUER}/protocol/openid-connect/token"
CLIENT = TokenExchange(client_id="acex-aiops", client_secret="s3cret")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def oidc(monkeypatch):
    auth.configure(ISSUER, "acex")
    monkeypatch.setattr(auth, "token_endpoint", lambda: ENDPOINT)
    yield
    auth.configure(None)


class KeycloakStub:
    """Answers the token endpoint as Keycloak does, and keeps what it was asked."""

    def __init__(self, status=200, body=None):
        self.status = status
        self.body = body if body is not None else {"access_token": "assistant-token", "token_type": "Bearer"}
        self.asked: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        return httpx.Response(self.status, json=self.body)


class TestTheToken:
    async def test_is_the_callers_own_without_oidc(self):
        assert await Delegation(None).token_for("user-token") == "user-token"

    async def test_is_exchanged_for_one_of_the_assistant_with_oidc(self, oidc):
        keycloak = KeycloakStub()
        token = await Delegation(CLIENT, keycloak.transport()).token_for("user-token")
        assert token == "assistant-token"
        [request] = keycloak.asked
        assert str(request.url) == ENDPOINT
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        assert form == {
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token": "user-token",
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
        }
        assert request.headers["authorization"] == httpx.BasicAuth("acex-aiops", "s3cret")._auth_header

    async def test_is_refused_with_oidc_and_no_client_to_exchange_with(self, oidc):
        with pytest.raises(DelegationError) as refused:
            await Delegation(None).token_for("user-token")
        assert refused.value.status == 503
        assert "ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_ID" in str(refused.value)

    async def test_is_refused_with_the_reason_the_identity_provider_gives(self, oidc):
        keycloak = KeycloakStub(
            403, {"error": "access_denied", "error_description": "Client is not within the token audience"}
        )
        with pytest.raises(DelegationError) as refused:
            await Delegation(CLIENT, keycloak.transport()).token_for("user-token")
        assert refused.value.status == 403
        assert "Client is not within the token audience" in str(refused.value)

    @pytest.mark.parametrize(
        "body",
        [
            {"error": "invalid_request", "error_description": "Invalid token"},
            {"error": "invalid_grant", "error_description": "Session not active"},
        ],
    )
    async def test_asks_the_caller_to_log_in_again_when_their_session_has_ended(self, oidc, body):
        # The API still accepts the token, but the session behind it is gone, so it cannot be exchanged.
        with pytest.raises(DelegationError) as ended:
            await Delegation(CLIENT, KeycloakStub(400, body).transport()).token_for("user-token")
        assert ended.value.status == 401
        assert "log in again" in str(ended.value)

    async def test_is_a_bad_gateway_when_the_assistants_own_client_is_refused(self, oidc):
        keycloak = KeycloakStub(401, {"error": "unauthorized_client"})
        with pytest.raises(DelegationError) as refused:
            await Delegation(CLIENT, keycloak.transport()).token_for("user-token")
        assert refused.value.status == 502
        assert "ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_SECRET" in str(refused.value)

    async def test_is_a_bad_gateway_when_the_identity_provider_cannot_be_reached(self, oidc):
        def unreachable(request):
            raise httpx.ConnectError("refused")

        with pytest.raises(DelegationError) as refused:
            await Delegation(CLIENT, httpx.MockTransport(unreachable)).token_for("user-token")
        assert refused.value.status == 502


class FakeAssistant:
    """An AI ops manager that answers with the token it was given to act with."""

    def __init__(self, delegation: Delegation):
        self.delegation = delegation

    async def ask(self, prompt, messages, *, access_token=None, **_):
        yield f"acting with {access_token}"


class TestTheRoutes:
    @staticmethod
    def client(delegation: Delegation) -> TestClient:
        app = FastAPI()
        app.include_router(ai_ops_router.create_router(SimpleNamespace(ai_ops_manager=FakeAssistant(delegation))))
        app.dependency_overrides[auth.get_current_user] = lambda: {"sub": "alice"}
        return TestClient(app, headers={"Authorization": "Bearer user-token"})

    def test_answer_as_the_assistant(self, oidc):
        keycloak = KeycloakStub()
        answer = self.client(Delegation(CLIENT, keycloak.transport())).post(
            "/api/v1/ai_ops/ai/ask", json={"prompt": "hi"}
        )
        assert answer.status_code == 200
        assert "acting with assistant-token" in answer.text

    def test_refuse_before_streaming_when_the_assistant_cannot_act(self, oidc):
        answer = self.client(Delegation(None)).post("/api/v1/ai_ops/ai/ask", json={"prompt": "hi"})
        assert answer.status_code == 503
        assert "ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_ID" in answer.json()["detail"]
