from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from acex.api import auth as _auth
from acex.api.routers.audit import create_router
from acex.audit import AuditLog
from acex.models.audit import AuditEvent
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


def call(minutes, user, method, route, status=200, session=None, path_params=None, count=None, last=None):
    at = T0 + timedelta(minutes=minutes)
    return AuditEvent(
        at=at,
        actor=user,
        action=f"api.{method.lower()}",
        summary=f"{method} {route} {status}",
        method=method,
        route=route,
        path_params=path_params,
        status=status,
        session_id=session,
        count=count,
        last_at=at + timedelta(minutes=last) if last else at,
    )


@pytest.fixture
def log():
    db = _Db()
    with Session(db.engine) as session:
        session.add_all(
            [
                AuditEvent(at=T0, actor="alice", action="job.started", summary="job #1", subject_type="job"),
                call(1, "u-a", "GET", "/api/v1/nodes", session="s1"),
                call(2, "u-a", "GET", "/api/v1/nodes/{id}", session="s1", path_params='{"id": "7"}', count=12, last=4),
                call(3, "u-a", "POST", "/api/v1/nodes", status=201, session="s1"),
                call(4, "u-b", "GET", "/api/v1/node_types", session="s2"),
                call(5, "u-b", "DELETE", "/api/v1/credentials/{name}", status=403, session="s2"),
                call(6, "u-b", "POST", "/api/v1/nodes", status=422),
            ]
        )
        session.commit()
    return AuditLog(db)


def routes(page):
    return [(e.method, e.route) for e in page.items]


def test_the_entries_of_actions_are_not_buried_by_the_calls(log):
    page = log.query()
    assert [e.action for e in page.items] == ["job.started"]
    assert page.items[0].method is None and page.items[0].route is None


def test_a_filter_only_a_call_has_lists_the_calls_without_asking_for_them(log):
    assert log.query(route="/api/v1/nodes").total == 4
    assert log.query(method="post").total == 2
    assert log.query(status=403).total == 1
    assert log.query(session_id="s1").total == 3


def test_kind_chooses_the_entries_the_calls_or_both(log):
    assert log.query(kind="events").total == 1
    assert log.query(kind="calls").total == 6
    assert log.query(kind="all").total == 7
    assert log.query(kind="events", route="/api/v1/nodes").total == 0


def test_a_route_matches_from_the_start_and_an_underscore_is_not_a_wildcard(log):
    assert routes(log.query(route="/api/v1/node_")) == [("GET", "/api/v1/node_types")]
    assert log.query(route="/api/v1/nodes/").total == 1


def test_a_person_and_a_time_are_filtered_and_a_joined_read_counts_from_its_first_to_its_last(log):
    assert log.query(kind="calls", actor="u-b").total == 3
    window = log.query(kind="calls", since=T0 + timedelta(minutes=4), until=T0 + timedelta(minutes=6))
    assert sorted(e.route for e in window.items) == [
        "/api/v1/credentials/{name}",
        "/api/v1/node_types",
        "/api/v1/nodes/{id}",
    ]


def test_a_joined_read_is_found_by_a_time_it_was_open(log):
    # Started at minute 2 and went on until minute 6.
    page = log.query(route="/api/v1/nodes/{id}", since=T0 + timedelta(minutes=5))
    assert [e.count for e in page.items] == [12]


def test_a_call_is_returned_with_what_was_recorded_and_the_latest_is_first(log):
    page = log.query(kind="calls", limit=2)
    assert routes(page) == [("POST", "/api/v1/nodes"), ("DELETE", "/api/v1/credentials/{name}")]
    joined = log.query(route="/api/v1/nodes/{id}").items[0]
    assert (joined.path_params, joined.count, joined.session_id) == ({"id": "7"}, 12, "s1")
    assert joined.last_at == T0 + timedelta(minutes=6)


def test_a_session_is_listed_in_the_order_it_happened_without_who(log):
    page = log.session_calls("s1")
    assert [(e.method, e.route) for e in page.items] == [
        ("GET", "/api/v1/nodes"),
        ("GET", "/api/v1/nodes/{id}"),
        ("POST", "/api/v1/nodes"),
    ]
    assert page.items[1].path_params == {"id": "7"} and page.items[1].count == 12
    assert page.items[0].path_params == {}
    assert all("actor" not in e.model_dump() and "session_id" not in e.model_dump() for e in page.items)
    assert log.session_calls("nobody").total == 0
    assert [e.method for e in log.session_calls("s1", limit=1, offset=2).items] == ["POST"]


def _client(monkeypatch, log, roles):
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(audit=log)))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "x", "roles": roles}
    monkeypatch.setattr(_auth, "OIDC_ISSUER_URL", "https://idp.example")
    monkeypatch.setattr(_auth, "AUTHZ_MODE", "enforce")
    monkeypatch.setattr(_auth, "_ROLES_CLAIMS", ("roles",))
    return TestClient(app)


@pytest.mark.parametrize(
    ("roles", "log_status", "session_status"),
    [
        ([], 403, 403),
        (["audit.read"], 200, 403),
        (["audit.sessions.read"], 403, 200),
        (["audit.*"], 200, 200),
    ],
)
def test_a_session_can_be_read_without_the_log(monkeypatch, log, roles, log_status, session_status):
    with _client(monkeypatch, log, roles) as client:
        assert client.get("/api/v1/audit").status_code == log_status
        sessions = client.get("/api/v1/audit/sessions/s1")
    assert sessions.status_code == session_status
    if session_status == 200:
        body = sessions.json()
        assert body["total"] == 3
        assert "actor" not in body["items"][0] and "session_id" not in body["items"][0]


def test_the_filters_are_the_parameters_of_the_route(monkeypatch, log):
    with _client(monkeypatch, log, ["audit.read"]) as client:
        found = client.get("/api/v1/audit", params={"session_id": "s2", "method": "get"}).json()
        assert [(e["route"], e["actor"]) for e in found["items"]] == [("/api/v1/node_types", "u-b")]
        assert client.get("/api/v1/audit", params={"kind": "all"}).json()["total"] == 7
        assert client.get("/api/v1/audit", params={"kind": "nonsense"}).status_code == 422


@pytest.mark.parametrize(("roles", "available"), [([], False), (["audit.read"], True)])
def test_the_statistics_are_for_those_who_may_read_the_log(monkeypatch, log, roles, available):
    kept = SimpleNamespace(database=SimpleNamespace(enabled=True), changes=True, clicks=False, user_id="pseudonym")
    recorder = SimpleNamespace(settings=kept)
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(audit=log, audit_requests=recorder)))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "x", "roles": roles}
    monkeypatch.setattr(_auth, "OIDC_ISSUER_URL", "https://idp.example")
    monkeypatch.setattr(_auth, "AUTHZ_MODE", "enforce")
    monkeypatch.setattr(_auth, "_ROLES_CLAIMS", ("roles",))
    with TestClient(app) as client:
        assert client.get("/api/v1/audit/usage/access").json() == {"available": available}
        assert (client.get("/api/v1/audit/usage").status_code == 403) is not available
