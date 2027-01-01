"""The models of the assistant and the analysis: the environment's chain, unless one is chosen in ACE-X."""

import pytest
from acex.ai_ops.catalog import ModelCatalog
from acex.ai_ops.chains import AIChainInvalid, AIChains
from acex.ai_ops.endpoints import Endpoints
from acex.ai_ops.organization import OrganizationContext
from acex.ai_ops.router import ModelRouter
from acex.api import auth
from acex.api.routers import ai_organization
from acex.audit import AuditLog
from acex.settings.ai_ops import AIChainLevel, AIOpsSettings, AIProvider
from acex_devkit.models.ai_chain import AIChainUpdate
from acex_devkit.models.ai_ops import AiChainLevel
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

ESSITY = AiChainLevel(provider="essity", model="gpt-6.1-sol")
BERGET = AiChainLevel(provider="berget", model="zai-org/GLM-5.2")


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _Settings:
    """The installation's settings as AIChains reads them: only their AI settings."""

    def __init__(self, **chains):
        self.ai_ops = AIOpsSettings(
            providers={
                "essity": AIProvider(name="essity", base_url="http://essity", api_key="k"),
                "berget": AIProvider(name="berget", base_url="http://berget", api_key="k"),
            },
            chains={"default": [AIChainLevel(provider="essity", model="gpt-6.1-sol")], **chains},
        )


class _Lab:
    def __init__(self, **chains):
        self.db = _Db()
        self.settings = _Settings(**chains)
        self.audit = AuditLog(self.db)
        self.chains = AIChains(self.db, self.settings, self.audit)

    def used(self, task: str) -> list[str]:
        return [level.label for level in self.chains.chain_for(task)]


class TestTheChainUsed:
    def test_a_task_uses_the_environments_chain_until_one_is_chosen(self):
        lab = _Lab(analysis="berget/zai-org/GLM-5.2")
        assert lab.used("chat") == ["essity/gpt-6.1-sol"]
        assert lab.used("analysis") == ["berget/zai-org/GLM-5.2"]

    def test_a_chosen_chain_overrides_the_environments_and_a_reset_brings_it_back(self):
        lab = _Lab()
        lab.chains.set("chat", AIChainUpdate(levels=[ESSITY, BERGET]), "alice")
        assert lab.used("chat") == ["essity/gpt-6.1-sol", "berget/zai-org/GLM-5.2"]
        assert lab.used("analysis") == ["essity/gpt-6.1-sol"]
        lab.chains.reset("chat", "alice")
        assert lab.used("chat") == ["essity/gpt-6.1-sol"]

    def test_tasks_that_cannot_be_chosen_keep_the_environments_chain(self):
        lab = _Lab()
        assert lab.used("agent") == ["essity/gpt-6.1-sol"]

    def test_a_level_whose_provider_is_gone_is_skipped(self):
        lab = _Lab()
        lab.chains.set("chat", AIChainUpdate(levels=[BERGET, ESSITY]), "alice")
        del lab.settings.ai_ops.providers["berget"]
        assert lab.used("chat") == ["essity/gpt-6.1-sol"]
        chat = lab.chains.get("chat")
        assert chat.unavailable == [BERGET] and chat.levels == [ESSITY]

    def test_an_override_with_no_usable_level_falls_back_to_the_default(self):
        lab = _Lab()
        lab.chains.set("chat", AIChainUpdate(levels=[BERGET]), "alice")
        del lab.settings.ai_ops.providers["berget"]
        assert lab.used("chat") == ["essity/gpt-6.1-sol"]

    def test_the_model_router_asks_for_the_chain_at_every_request(self):
        lab = _Lab()
        ai = lab.settings.ai_ops
        endpoints = Endpoints(ai)
        router = ModelRouter(ai, endpoints, ModelCatalog(ai, endpoints), lab.chains.chain_for)
        assert [target.level.label for target in router.resolve("chat")] == ["essity/gpt-6.1-sol"]
        lab.chains.set("chat", AIChainUpdate(levels=[BERGET]), "alice")
        assert [target.level.label for target in router.resolve("chat")] == ["berget/zai-org/GLM-5.2"]


class TestChoosing:
    def test_a_provider_that_is_not_configured_is_refused(self):
        lab = _Lab()
        with pytest.raises(AIChainInvalid, match="No AI provider named groq. The providers are: berget, essity"):
            lab.chains.set("chat", AIChainUpdate(levels=[AiChainLevel(provider="groq", model="m")]), "alice")

    def test_what_each_task_uses_its_default_and_its_override_are_described(self):
        lab = _Lab()
        lab.chains.set("analysis", AIChainUpdate(levels=[BERGET]), "alice")
        chat, analysis = lab.chains.list()
        assert (chat.task, chat.levels, chat.default, chat.override) == ("chat", [ESSITY], [ESSITY], None)
        assert (analysis.levels, analysis.default, analysis.override) == ([BERGET], [ESSITY], [BERGET])

    def test_without_ai_the_default_is_empty(self):
        lab = _Lab()
        lab.settings.ai_ops = AIOpsSettings(providers={}, chains={})
        assert lab.chains.get("chat").default == []

    def test_choosing_and_resetting_are_audited(self):
        lab = _Lab()
        lab.chains.set("chat", AIChainUpdate(levels=[ESSITY, BERGET]), "alice")
        lab.chains.reset("chat", "bob")
        lab.chains.reset("chat", "bob")  # nothing to reset: not audited again
        events = lab.audit.query().items
        assert [(e.actor, e.action, e.subject_label) for e in events] == [
            ("bob", "ai.chain.reset", "chat"),
            ("alice", "ai.chain.set", "chat"),
        ]


class TestTheApi:
    @staticmethod
    def client(lab: _Lab) -> TestClient:
        app = FastAPI()
        engine = type("Engine", (), {"organization_context": OrganizationContext(lab.db), "ai_chains": lab.chains})
        app.include_router(ai_organization.create_router(engine))
        # The routes' permissions are tested elsewhere.
        app.dependency_overrides[auth.get_current_user] = lambda: {"preferred_username": "alice"}
        return TestClient(app)

    def test_it_reads_chooses_and_resets_a_chain(self):
        lab = _Lab()
        client = self.client(lab)
        body = {"levels": [ESSITY.model_dump(), BERGET.model_dump()]}
        chosen = client.put("/api/v1/ai_settings/chains/chat", json=body)
        assert chosen.status_code == 200 and chosen.json()["levels"] == body["levels"]
        assert [c["task"] for c in client.get("/api/v1/ai_settings/chains").json()] == ["chat", "analysis"]
        reset = client.delete("/api/v1/ai_settings/chains/chat").json()
        assert reset["override"] is None and reset["levels"] == [ESSITY.model_dump()]

    def test_an_unknown_task_or_provider_or_no_levels_is_refused(self):
        client = self.client(_Lab())
        level = {"provider": "essity", "model": "gpt-6.1-sol"}
        assert client.put("/api/v1/ai_settings/chains/agent", json={"levels": [level]}).status_code == 422
        assert client.put("/api/v1/ai_settings/chains/chat", json={"levels": []}).status_code == 422
        refused = client.put("/api/v1/ai_settings/chains/chat", json={"levels": [{"provider": "groq", "model": "m"}]})
        assert refused.status_code == 422 and "No AI provider named groq" in refused.json()["detail"]
