"""The organization context: what the administrators tell every AI about the organization, kept in the database."""

from acex.ai_ops.chains import AIChains
from acex.ai_ops.organization import OrganizationContext
from acex.api import auth
from acex.api.routers import ai_organization
from acex_devkit.knowledge import Knowledge
from acex_devkit.models.ai_organization import AIOrganizationContextUpdate
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


def test_there_is_none_until_one_is_written():
    prompt = OrganizationContext(_Db())
    assert prompt.text() == "" and prompt.get().text == ""


def test_it_is_written_and_rewritten_in_one_place():
    prompt = OrganizationContext(_Db())
    prompt.set(AIOrganizationContextUpdate(text="We are ACME."))
    prompt.set(AIOrganizationContextUpdate(text="We are ACME. Sites are named after airports."))
    assert prompt.text() == "We are ACME. Sites are named after airports."


def test_the_api_reads_and_writes_it():
    app = FastAPI()
    db = _Db()
    chains = AIChains(db, None, None)
    engine = type("Engine", (), {"organization_context": OrganizationContext(db), "ai_chains": chains})
    app.include_router(ai_organization.create_router(engine))
    app.dependency_overrides[auth.get_current_user] = lambda: {}  # the routes' permissions are tested elsewhere
    client = TestClient(app)
    assert client.put("/api/v1/ai_settings/organization_context", json={"text": "We are ACME."}).status_code == 200
    assert client.get("/api/v1/ai_settings/organization_context").json()["text"] == "We are ACME."
    general = client.get("/api/v1/ai_settings/general_prompt").json()
    assert general == {"platform": Knowledge.platform(), "organization": "We are ACME."}
