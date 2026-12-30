"""AI agents: a persona, a chain of models and an identity of their own.

An agent acts in ACEX as a client of the identity provider. Its secret is kept in the credential store, owned by the
agent, and never returned. Checking its identity logs in as the agent and shows what the identity provider gives it;
ACEX decides nothing about what an agent may do.
"""

from base64 import b64decode
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from acex.ai_agents import AIAgentConflict, AIAgentInvalid, AIAgentManager, AIAgentNotFound
from acex.api import auth
from acex.api.routers import ai_agents as ai_agents_router
from acex.credentials.credential_manager import CredentialManager
from acex.models.ai_agent import AIAgentLevel
from acex_devkit.models.ai_agent import AIAgentCreate, AIAgentUpdate
from acex_devkit.models.credential import CredentialCreate
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from jose import JWTError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

ISSUER = "https://idp.example/realms/acex"
ENDPOINT = f"{ISSUER}/protocol/openid-connect/token"
AI_OPS = SimpleNamespace(providers={"azure": object(), "local": object()})


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class IdentityProviderStub:
    """Answers the token endpoint as an OAuth identity provider does, and keeps what it was asked."""

    def __init__(self, status=200, body=None):
        self.status = status
        self.body = body if body is not None else {"access_token": "agent-token", "expires_in": 300}
        self.asked: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        return httpx.Response(self.status, json=self.body)


@pytest.fixture
def credentials():
    return CredentialManager(_Db(), Fernet.generate_key().decode())


@pytest.fixture
def agents(credentials):
    return AIAgentManager(credentials.db, credentials, AI_OPS)


@pytest.fixture
def oidc(monkeypatch):
    auth.configure(ISSUER, "acex")
    auth.configure_authorization("off", ("realm_access.roles", "resource_access.{audience}.roles"))
    monkeypatch.setattr(auth, "token_endpoint", lambda: ENDPOINT)
    yield
    auth.configure(None)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def noc(**fields) -> AIAgentCreate:
    return AIAgentCreate(
        **{
            "name": "noc",
            "system_prompt": "You watch the network.",
            "models": [{"provider": "azure", "model": "gpt-6.1", "reasoning_effort": "high"}],
            "client_id": "acex-agent-noc",
            "client_secret": "s3cret",
            **fields,
        }
    )


def secret_of(credentials, agent) -> dict:
    [credential] = [c for c in credentials.query() if c.name == f"ai-agent-{agent.name}"]
    return credentials.get_secret(credential.id).fields


class TestAnAgent:
    def should_keep_its_secret_in_the_credential_store_and_never_show_it(self, agents, credentials):
        agent = agents.create(noc())
        assert "s3cret" not in agent.model_dump_json()
        assert secret_of(credentials, agent) == {"client_id": "acex-agent-noc", "client_secret": "s3cret"}
        [credential] = credentials.query()
        assert (credential.name, credential.credential_type) == ("ai-agent-noc", "oauth_client")

    def should_keep_its_chain_of_models_in_order(self, agents):
        models = [{"provider": "azure", "model": "gpt-6.1"}, {"provider": "local", "model": "qwen3:32b"}]
        agent = agents.create(noc(models=models))
        assert [(m.provider, m.model) for m in agents.get(agent.id).models] == [
            ("azure", "gpt-6.1"),
            ("local", "qwen3:32b"),
        ]

    def should_take_an_empty_chain_for_the_installations_own(self, agents):
        assert agents.create(noc(models=[])).models == []

    def should_refuse_a_provider_that_is_not_configured(self, agents, credentials):
        with pytest.raises(AIAgentInvalid, match="No AI provider named groq. The providers are: azure, local"):
            agents.create(noc(models=[{"provider": "groq", "model": "x"}]))
        assert credentials.query() == []

    @pytest.mark.parametrize("changed", [{"name": "other"}, {"client_id": "other-client"}])
    def should_refuse_a_name_or_client_another_agent_has(self, agents, credentials, changed):
        agents.create(noc())
        with pytest.raises(AIAgentConflict):
            agents.create(noc(**changed))
        assert len(credentials.query()) == 1

    def should_be_listed_by_name(self, agents):
        agents.create(noc(name="zeta", client_id="z"))
        agents.create(noc(name="alpha", client_id="a"))
        assert [agent.name for agent in agents.list()] == ["alpha", "zeta"]

    def should_not_be_found_when_it_does_not_exist(self, agents):
        with pytest.raises(AIAgentNotFound):
            agents.get(7)


class TestChangingAnAgent:
    def should_count_a_revision_each_time_the_prompt_changes(self, agents):
        agent = agents.create(noc())
        assert agent.revision == 1
        assert agents.update(agent.id, AIAgentUpdate(system_prompt="You watch it closely.")).revision == 2
        assert agents.update(agent.id, AIAgentUpdate(system_prompt="You watch it closely.")).revision == 2
        assert agents.update(agent.id, AIAgentUpdate(description="NOC")).revision == 2

    def should_clear_a_limit_sent_as_null_and_keep_a_field_sent_as_null(self, agents):
        agent = agents.create(noc(max_rounds=8))
        changed = agents.update(agent.id, AIAgentUpdate.model_validate({"max_rounds": None, "name": None}))
        assert (changed.max_rounds, changed.name) == (None, "noc")

    def should_keep_the_secret_when_only_the_client_id_changes(self, agents, credentials):
        agent = agents.create(noc())
        agents.update(agent.id, AIAgentUpdate(client_id="acex-agent-noc-2"))
        assert secret_of(credentials, agent) == {"client_id": "acex-agent-noc-2", "client_secret": "s3cret"}

    def should_replace_the_secret_when_a_new_one_is_sent(self, agents, credentials):
        agent = agents.create(noc())
        agents.update(agent.id, AIAgentUpdate(client_secret="n3w"))
        assert secret_of(credentials, agent)["client_secret"] == "n3w"

    def should_rename_its_credential_with_it(self, agents, credentials):
        agent = agents.create(noc())
        renamed = agents.update(agent.id, AIAgentUpdate(name="noc-night"))
        assert [c.name for c in credentials.query()] == ["ai-agent-noc-night"]
        assert secret_of(credentials, renamed)["client_secret"] == "s3cret"

    def should_refuse_a_name_another_agent_has(self, agents):
        agents.create(noc(name="day", client_id="day"))
        night = agents.create(noc(name="night", client_id="night"))
        with pytest.raises(AIAgentConflict, match="'day' already has the name 'day'"):
            agents.update(night.id, AIAgentUpdate(name="day"))

    def should_refuse_a_provider_that_is_not_configured(self, agents):
        agent = agents.create(noc())
        with pytest.raises(AIAgentInvalid):
            agents.update(agent.id, AIAgentUpdate(models=[{"provider": "groq", "model": "x"}]))

    def should_replace_its_chain_of_models_and_keep_it_when_not_sent(self, agents):
        agent = agents.create(noc(models=[{"provider": "azure", "model": "gpt-6.1"}]))
        chain = [{"provider": "local", "model": "qwen3:32b"}, {"provider": "azure", "model": "gpt-6.1"}]
        agents.update(agent.id, AIAgentUpdate(models=chain))
        agents.update(agent.id, AIAgentUpdate(description="NOC"))
        assert [(m.provider, m.model) for m in agents.get(agent.id).models] == [
            ("local", "qwen3:32b"),
            ("azure", "gpt-6.1"),
        ]

    def should_take_its_credential_and_its_models_with_it_when_deleted(self, agents, credentials):
        agent = agents.create(noc())
        agents.delete(agent.id)
        assert agents.list() == [] and credentials.query() == []
        with agents.session() as session:
            assert session.exec(select(AIAgentLevel)).all() == []


@pytest.mark.anyio
class TestCheckingTheIdentity:
    async def should_log_in_as_the_agent_and_show_what_its_token_holds(self, agents, oidc, monkeypatch):
        claims = {"azp": "acex-agent-noc", "resource_access": {"acex": {"roles": ["nodes.read", "oper.read"]}}}
        monkeypatch.setattr(auth, "claims_of", lambda token: claims if token == "agent-token" else {})
        idp = IdentityProviderStub()
        agents.transport = idp.transport()
        agent = agents.create(noc())

        result = await agents.verify(agent.id)

        assert result.ok and result.error is None
        assert (result.azp, result.roles, result.permissions, result.expires_in) == (
            "acex-agent-noc",
            ["nodes.read", "oper.read"],
            ["nodes.read", "oper.read"],
            300,
        )
        [request] = idp.asked
        assert parse_qs(request.content.decode()) == {"grant_type": ["client_credentials"]}
        user, _, password = b64decode(request.headers["authorization"].split()[1]).decode().partition(":")
        assert (user, password) == ("acex-agent-noc", "s3cret")
        assert agents.get(agent.id).verified_at is not None

    async def should_fail_when_the_identity_provider_refuses_the_client(self, agents, oidc):
        agents.transport = IdentityProviderStub(
            401, {"error": "unauthorized_client", "error_description": "Bad secret"}
        ).transport()
        agent = agents.create(noc())
        result = await agents.verify(agent.id)
        assert not result.ok
        assert result.error == "The identity provider refused the agent's client: Bad secret"
        stored = agents.get(agent.id)
        assert (stored.verified_at, stored.verification_error) == (None, result.error)

    async def should_fail_when_the_api_would_refuse_the_token(self, agents, oidc, monkeypatch):
        monkeypatch.setattr(auth, "claims_of", lambda token: (_ for _ in ()).throw(JWTError("Invalid audience")))
        agents.transport = IdentityProviderStub().transport()
        result = await agents.verify(agents.create(noc()).id)
        assert result.error == "The identity provider gave the agent a token that the API refuses: Invalid audience"

    async def should_fail_when_the_token_is_another_clients(self, agents, oidc, monkeypatch):
        monkeypatch.setattr(auth, "claims_of", lambda token: {"azp": "someone-else"})
        agents.transport = IdentityProviderStub().transport()
        result = await agents.verify(agents.create(noc()).id)
        assert not result.ok and result.azp == "someone-else"

    async def should_say_there_is_nothing_to_check_without_an_identity_provider(self, agents):
        result = await agents.verify(agents.create(noc()).id)
        assert result.error == "No identity provider is configured, so the agent has no identity to check."

    async def should_clear_a_good_result_when_the_identity_changes(self, agents, oidc, monkeypatch):
        monkeypatch.setattr(auth, "claims_of", lambda token: {"azp": "acex-agent-noc"})
        agents.transport = IdentityProviderStub().transport()
        agent = agents.create(noc())
        await agents.verify(agent.id)
        assert agents.update(agent.id, AIAgentUpdate(client_secret="n3w")).verified_at is None


class TestTheApi:
    @pytest.fixture
    def client(self, agents):
        app = FastAPI()
        app.include_router(ai_agents_router.create_router(SimpleNamespace(ai_agents=agents)))
        app.dependency_overrides[auth.get_current_user] = lambda: {}  # the routes' permissions are tested elsewhere
        return TestClient(app)

    def should_create_read_change_and_delete_an_agent(self, client):
        body = noc().model_dump()
        created = client.post("/api/v1/ai_agents", json=body)
        assert created.status_code == 201 and "client_secret" not in created.json()
        id = created.json()["id"]
        assert client.get(f"/api/v1/ai_agents/{id}").json()["name"] == "noc"
        assert client.patch(f"/api/v1/ai_agents/{id}", json={"enabled": False}).json()["enabled"] is False
        assert [a["name"] for a in client.get("/api/v1/ai_agents").json()] == ["noc"]
        assert client.delete(f"/api/v1/ai_agents/{id}").status_code == 204
        assert client.get(f"/api/v1/ai_agents/{id}").status_code == 404

    def should_answer_a_refusal_with_its_status_and_reason(self, client):
        client.post("/api/v1/ai_agents", json=noc().model_dump())
        taken = client.post("/api/v1/ai_agents", json=noc(name="other").model_dump())
        assert taken.status_code == 409 and "client id 'acex-agent-noc'" in taken.json()["detail"]
        unknown = client.post(
            "/api/v1/ai_agents",
            json=noc(name="x", client_id="x", models=[{"provider": "groq", "model": "m"}]).model_dump(),
        )
        assert unknown.status_code == 422 and "groq" in unknown.json()["detail"]
        assert client.post("/api/v1/ai_agents/99/verify").status_code == 404

    def should_refuse_an_agent_without_a_secret(self, client):
        body = noc().model_dump()
        del body["client_secret"]
        assert client.post("/api/v1/ai_agents", json=body).status_code == 422


def test_the_credential_store_refuses_fields_an_oauth_client_does_not_have(credentials):
    with pytest.raises(HTTPException):
        credentials.create(CredentialCreate(name="x", credential_type="oauth_client", fields={"password": "p"}))
