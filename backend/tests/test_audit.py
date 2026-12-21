"""The audit log: who did what. Jobs people start and handle are audited where the job manager carries them out."""

import asyncio
from types import SimpleNamespace

import pytest
from acex.api import auth as _auth
from acex.api.actor import bind_actor
from acex.api.routers.audit import create_router
from acex.audit import AuditLog
from acex.jobs import JobManager
from acex.jobs.registry import JobType, JobTypeRegistry
from acex.models.authorship import CLIENT
from acex_devkit.models.job import JobState
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _Producer:
    configured = True

    def publish(self, job_type, job_id):
        pass


class _Ping(BaseModel):
    node_id: int


def _manager(db) -> JobManager:
    job_types = JobTypeRegistry()
    job_types.register(JobType("acex.ztp.ping", data=_Ping))
    return JobManager(db, _Producer(), job_types)


def actions(db, **filters):
    return [(e.actor, e.action, e.subject_label) for e in AuditLog(db).query(**filters).items]


def test_a_job_started_on_its_own_is_audited_and_the_jobs_of_a_batch_are_not():
    db = _Db()
    jobs = _manager(db)

    job = jobs.enqueue("acex.ztp.ping", {"node_id": 1}, created_by="alice")
    batch = jobs.enqueue_batch("acex.ztp.ping", [{"node_id": 2}, {"node_id": 3}], created_by="bob")

    assert actions(db) == [
        ("bob", "job.started", f"acex.ztp.ping #{batch.id}"),
        ("alice", "job.started", f"acex.ztp.ping #{job.id}"),
    ]


def test_handling_a_job_is_audited_with_who_did_it():
    db = _Db()
    jobs = _manager(db)
    first = jobs.enqueue("acex.ztp.ping", {"node_id": 1}, created_by="alice")
    second = jobs.enqueue("acex.ztp.ping", {"node_id": 2}, created_by="alice")

    jobs.cancel(first.id, cancelled_by="sub-of-bob", actor="bob")
    jobs.requeue(first.id, actor="bob")
    jobs.delete(second.id, actor="carol")
    jobs.purge(JobState.queued, actor="carol")

    assert [(a, act) for a, act, _ in actions(db)][:4] == [
        ("carol", "jobs.purged"),
        ("carol", "job.deleted"),
        ("bob", "job.requeued"),
        ("bob", "job.cancelled"),
    ]
    # The entry outlives the job it is about.
    assert actions(db, action="job.deleted")[0][2] == f"acex.ztp.ping #{second.id}"


def test_the_log_is_filtered_by_actor_action_and_subject():
    db = _Db()
    jobs = _manager(db)
    job = jobs.enqueue("acex.ztp.ping", {"node_id": 1}, created_by="alice")
    jobs.enqueue("acex.ztp.ping", {"node_id": 2}, created_by="bob")

    assert len(actions(db, actor="alice")) == 1
    assert len(actions(db, action="job.")) == 2
    assert len(actions(db, action="cve.")) == 0
    assert len(actions(db, subject_type="job", subject_id=str(job.id))) == 1
    assert len(actions(db, q="#")) == 2


def test_a_decision_names_the_client_it_was_made_through():
    db = _Db()
    jobs = _manager(db)
    jobs.enqueue("acex.ztp.ping", {"node_id": 1}, created_by="alice")
    bound = CLIENT.set("acex-aiops")
    try:
        jobs.enqueue("acex.ztp.ping", {"node_id": 2}, created_by="alice")
    finally:
        CLIENT.reset(bound)

    assert [e.client for e in AuditLog(db).query(actor="alice").items] == ["acex-aiops", None]
    assert len(AuditLog(db).query(client="acex-aiops").items) == 1


def test_the_client_of_a_request_is_the_azp_of_its_token():
    async def bound(user):
        await bind_actor(user)
        return CLIENT.get()

    assert asyncio.run(bound({"sub": "alice", "azp": "acex-aiops"})) == "acex-aiops"
    assert asyncio.run(bound({})) is None


@pytest.mark.parametrize(("roles", "expected"), [([], 403), (["audit.read"], 200)])
def test_reading_the_log_needs_its_permission(monkeypatch, roles, expected):
    db = _Db()
    _manager(db).enqueue("acex.ztp.ping", {"node_id": 1}, created_by="alice")
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(audit=AuditLog(db))))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "x", "roles": roles}
    monkeypatch.setattr(_auth, "OIDC_ISSUER_URL", "https://idp.example")
    monkeypatch.setattr(_auth, "AUTHZ_MODE", "enforce")
    monkeypatch.setattr(_auth, "_ROLES_CLAIMS", ("roles",))

    with TestClient(app) as client:
        response = client.get("/api/v1/audit")

    assert response.status_code == expected
    if expected == 200:
        assert response.json()["items"][0]["action"] == "job.started"
