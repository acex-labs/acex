import json
import logging
import time
from datetime import UTC, datetime, timedelta

import pytest
from acex.api import auth
from acex.audit import AuditLog, RequestRecord
from acex.audit.requests import DatabaseTarget, ReadCollapser, pseudonym
from acex.automation_engine.automationengine import AutomationEngine
from acex.database import Connection
from acex.models.audit import AuditEvent
from acex.settings import Settings
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jose import jwk, jwt
from sqlmodel import select

ISSUER = "https://keycloak.example/realms/acex"
CREDENTIALS = "/api/v1/inventory/credentials"
READER = {"sub": "alice", "resource_access": {"acex": {"roles": ["credentials.*"]}}}
NEW_CREDENTIAL = {"name": "lab", "credential_type": "userpass", "fields": {"username": "u", "password": "hunter2"}}


def another(name: str) -> dict:
    return {**NEW_CREDENTIAL, "name": name}


@pytest.fixture
def make(tmp_path, monkeypatch):
    """Build the app with the given audit settings. Returns what is needed to call it and to look in its database."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACEX_CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public = jwk.RSAKey(
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode(),
        "RS256",
    ).to_dict()
    public["kid"] = "test"
    monkeypatch.setattr(auth, "_get_jwks", lambda force_refresh=False: {"keys": [public]})

    def token(**claims):
        # Every route reads and writes with these; reading a login in the clear needs more.
        roles = {"resource_access": {"acex": {"roles": ["*.read", "*.write"]}}}
        body = {"iss": ISSUER, "aud": "acex", "sub": "someone", **roles, **claims}
        return jwt.encode(body, pem, algorithm="RS256", headers={"kid": "test"})

    def headers(**claims):
        return {"Authorization": f"Bearer {token(**claims)}"}

    def build(audit: dict | None = None, targets=()):
        settings = Settings(oidc={"issuer_url": ISSUER}, authz={"mode": "enforce"}, audit=audit or {})
        engine = AutomationEngine(db_connection=Connection(), settings=settings)
        engine.db.create_tables()
        for target in targets:
            engine.add_audit_target(target)
        return engine

    def calls(engine) -> list[AuditEvent]:
        session = next(engine.db.get_session())
        try:
            return list(session.exec(select(AuditEvent).where(AuditEvent.method.is_not(None)).order_by(AuditEvent.id)))
        finally:
            session.close()

    yield build, headers, calls
    auth.set_dev_mode(False)
    auth.configure(None)


ON = {"changes": True, "pseudonym_key": "a-secret-key", "database": {"enabled": True}}


def test_nothing_is_recorded_with_no_audit_setting(make):
    build, headers, calls = make
    engine = build()
    with TestClient(engine.create_app()) as client:
        assert client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers()).status_code in (200, 201)
    assert calls(engine) == []
    assert not engine.audit_requests.enabled


def test_a_change_is_recorded_with_who_how_and_where_but_not_what_it_carried(make):
    build, headers, calls = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        sent = client.post(
            CREDENTIALS + "?token=in-the-query",
            json=NEW_CREDENTIAL,
            headers={**headers(sub="alice", preferred_username="Alice A"), "X-ACEX-Session": "tab-7f3a"},
        )
        assert sent.status_code in (200, 201)
    (row,) = calls(engine)
    assert (row.method, row.route, row.status, row.session_id) == ("POST", CREDENTIALS, sent.status_code, "tab-7f3a")
    assert row.action == "api.post"
    assert row.actor == pseudonym("a-secret-key", "alice")
    assert "alice" not in row.actor.lower() and "Alice" not in row.actor
    everything = json.dumps(row.model_dump(mode="json"))
    for secret in ("hunter2", "in-the-query", "Bearer", "Alice A"):
        assert secret not in everything


def test_the_ids_in_the_path_are_recorded_as_the_route_with_their_values(make):
    build, headers, calls = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        client.delete(f"{CREDENTIALS}/41", headers=headers())
    (row,) = calls(engine)
    assert row.route == f"{CREDENTIALS}/{{id}}"
    assert json.loads(row.path_params) == {"id": "41"}


def test_a_plain_read_is_not_recorded_but_reading_a_login_in_the_clear_is(make):
    build, headers, calls = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        created = client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers(**READER)).json()
        client.get(CREDENTIALS, headers=headers(**READER))
        secret = client.get(f"{CREDENTIALS}/{created['id']}/secret", headers=headers(**READER))
        assert secret.status_code == 200
    assert [(r.method, r.route) for r in calls(engine)] == [
        ("POST", CREDENTIALS),
        ("GET", f"{CREDENTIALS}/{{id}}/secret"),
    ]


def test_a_refused_call_is_recorded_and_a_call_without_a_caller_is_not(make):
    build, headers, calls = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        created = client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers(**READER)).json()
        refused = client.get(f"{CREDENTIALS}/{created['id']}/secret", headers=headers())
        assert refused.status_code == 403
        assert client.post(CREDENTIALS, json=another("no token")).status_code == 401
        assert client.get("/api/v1/no/such/route", headers=headers()).status_code == 404
    assert [(r.method, r.status) for r in calls(engine)][1:] == [("GET", 403)]
    assert len(calls(engine)) == 2


def test_the_same_person_gets_the_same_id_and_another_key_gives_another():
    assert pseudonym("k", "alice") == pseudonym("k", "alice")
    assert pseudonym("k", "alice") != pseudonym("k", "bob")
    assert pseudonym("k", "alice") != pseudonym("other", "alice")
    assert "alice" not in pseudonym("k", "alice")


@pytest.mark.parametrize(("mode", "expected"), [("name", "Alice A"), ("none", "unknown")], ids=["the name", "no one"])
def test_the_person_is_written_as_the_settings_say(make, mode, expected):
    build, headers, calls = make
    engine = build({**ON, "user_id": mode})
    with TestClient(engine.create_app()) as client:
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers(sub="alice", preferred_username="Alice A"))
    (row,) = calls(engine)
    assert row.actor == expected


def test_the_calls_of_a_client_named_in_the_settings_are_not_recorded(make):
    build, headers, calls = make
    engine = build({**ON, "exclude_clients": "collection-agent, acex-worker"})
    with TestClient(engine.create_app()) as client:
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers(azp="collection-agent"))
        client.post(CREDENTIALS, json=another("by a person"), headers=headers(azp="acex-frontend"))
    assert len(calls(engine)) == 1


def test_a_call_names_the_client_it_came_through(make):
    build, headers, calls = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers(azp="acex-aiops"))
        client.post(CREDENTIALS, json=another("by a person"), headers=headers())
    assert [row.client for row in calls(engine)] == ["acex-aiops", None]


def test_a_session_id_that_is_not_one_is_dropped(make):
    build, headers, calls = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers={**headers(), "X-ACEX-Session": "bad id; drop table"})
    assert calls(engine)[0].session_id is None


def test_the_api_does_not_start_on_settings_that_would_record_nothing(make):
    build, _, _ = make
    with pytest.raises(ValueError, match="where to keep what is recorded"):
        build({"changes": True, "pseudonym_key": "k"}).create_app()
    with pytest.raises(ValueError, match="ACEX_AUDIT_PSEUDONYM_KEY"):
        build({"changes": True, "database": {"enabled": True}}).create_app()
    # Not asked for, so not checked.
    assert build({"user_id": "pseudonym"}).create_app() is not None


class Collect:
    def __init__(self):
        self.records: list[RequestRecord] = []

    def write(self, records):
        self.records.extend(records)


class Broken:
    def write(self, records):
        raise RuntimeError("the target is down")


def test_a_target_written_in_code_gets_the_calls_and_one_that_fails_fails_nothing(make, caplog):
    build, headers, calls = make
    collect = Collect()
    engine = build({"changes": True, "user_id": "name"}, targets=[Broken(), collect])
    with caplog.at_level(logging.ERROR, logger="acex.audit.recorder"), TestClient(engine.create_app()) as client:
        sent = client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers(preferred_username="alice"))
        assert sent.status_code in (200, 201)
    assert [(r.user_id, r.method, r.route) for r in collect.records] == [("alice", "POST", CREDENTIALS)]
    assert "the target is down" in caplog.text


def test_each_call_is_one_json_line_in_the_log_target(make, caplog):
    build, headers, _ = make
    engine = build({"changes": True, "pseudonym_key": "k", "log": {"enabled": True}})
    with caplog.at_level(logging.INFO, logger="acex.audit.requests"), TestClient(engine.create_app()) as client:
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers())
    (line,) = [r.getMessage() for r in caplog.records if r.name == "acex.audit.requests"]
    entry = json.loads(line)
    assert (entry["method"], entry["route"]) == ("POST", CREDENTIALS)
    assert entry["user_id"].startswith("u-")


def test_old_calls_are_removed_and_the_entries_that_are_not_calls_stay(make):
    build, _, calls = make
    engine = build(ON)
    now = datetime.now(UTC)
    old, new = now - timedelta(days=91), now - timedelta(days=89)
    session = next(engine.db.get_session())
    session.add_all(
        [
            AuditEvent(
                at=old, actor="u-1", action="api.post", summary="old call", method="POST", route="/r", status=200
            ),
            AuditEvent(
                at=new, actor="u-1", action="api.post", summary="new call", method="POST", route="/r", status=200
            ),
            AuditEvent(at=old, actor="Alice", action="job.started", summary="an old job, which is not a call"),
        ]
    )
    session.commit()
    session.close()
    assert DatabaseTarget(engine.db, 90).purge(now) == 1
    assert [r.summary for r in calls(engine)] == ["new call"]
    session = next(engine.db.get_session())
    assert session.exec(select(AuditEvent).where(AuditEvent.action == "job.started")).one()
    session.close()


READS = {"reads": True, "pseudonym_key": "a-secret-key", "database": {"enabled": True}}


def test_reads_are_not_recorded_unless_asked_for_and_then_only_reads(make):
    build, headers, calls = make
    engine = build(READS)
    with TestClient(engine.create_app()) as client:
        client.get(CREDENTIALS, headers=headers())
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers())
    assert [(r.method, r.route, r.count) for r in calls(engine)] == [("GET", CREDENTIALS, 1)]


def test_identical_reads_are_one_row_with_how_many_they_were_and_when_the_first_and_last_came(make):
    build, headers, calls = make
    engine = build(READS)
    with TestClient(engine.create_app()) as client:
        for _ in range(5):
            client.get(CREDENTIALS, headers={**headers(sub="alice"), "X-ACEX-Session": "tab-1"})
        client.get(CREDENTIALS, headers={**headers(sub="alice"), "X-ACEX-Session": "tab-2"})
        client.get(CREDENTIALS, headers={**headers(sub="bob"), "X-ACEX-Session": "tab-1"})
    rows = calls(engine)
    assert sorted((r.session_id, r.count) for r in rows) == [("tab-1", 1), ("tab-1", 5), ("tab-2", 1)]
    five = next(r for r in rows if r.count == 5)
    assert five.last_at >= five.at


def test_reads_through_another_client_are_not_joined(make):
    build, headers, calls = make
    engine = build(READS)
    with TestClient(engine.create_app()) as client:
        for azp in ("acex", "acex", "acex-aiops"):
            client.get(CREDENTIALS, headers={**headers(sub="alice", azp=azp), "X-ACEX-Session": "tab-1"})
    assert sorted((r.client, r.count) for r in calls(engine)) == [("acex", 2), ("acex-aiops", 1)]


def test_a_row_for_every_read_when_joining_is_off(make):
    build, headers, calls = make
    engine = build({**READS, "collapse_seconds": 0})
    with TestClient(engine.create_app()) as client:
        for _ in range(3):
            client.get(CREDENTIALS, headers=headers())
    assert [r.count for r in calls(engine)] == [1, 1, 1]


def test_reading_a_login_in_the_clear_is_one_row_each_time_also_when_reads_are_joined(make):
    build, headers, calls = make
    engine = build({**ON, "reads": True})
    with TestClient(engine.create_app()) as client:
        created = client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=headers(**READER)).json()
        for _ in range(2):
            client.get(f"{CREDENTIALS}/{created['id']}/secret", headers=headers(**READER))
        client.get(CREDENTIALS, headers=headers(**READER))
        client.get(CREDENTIALS, headers=headers(**READER))
    assert [(r.method, r.route, r.count) for r in calls(engine)] == [
        ("POST", CREDENTIALS, 1),
        ("GET", f"{CREDENTIALS}/{{id}}/secret", 1),
        ("GET", f"{CREDENTIALS}/{{id}}/secret", 1),
        ("GET", CREDENTIALS, 2),
    ]


def _read(at, route="/api/v1/ztp/calls", user="u-1", status=200, **ids):
    return RequestRecord(
        at=at, user_id=user, method="GET", route=route, path_params=ids, status=status, collapsible=True
    )


def test_a_joined_row_is_open_for_the_time_set_from_its_first_read_and_the_next_read_starts_another():
    start = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    collapser = ReadCollapser(300)
    ready = []
    for second in range(0, 600, 3):
        ready += collapser.add(_read(start + timedelta(seconds=second)))
    ready += collapser.everything()
    assert [(r.count, r.at, r.last_at) for r in ready] == [
        (100, start, start + timedelta(seconds=297)),
        (100, start + timedelta(seconds=300), start + timedelta(seconds=597)),
    ]


def test_reads_that_differ_in_route_ids_or_status_are_not_joined():
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    collapser = ReadCollapser(300)
    for record in (
        _read(now),
        _read(now, route="/other"),
        _read(now, id="1"),
        _read(now, id="2"),
        _read(now, status=404),
    ):
        assert collapser.add(record) == []
    assert len(collapser.everything()) == 5


def test_a_row_that_has_been_open_long_enough_is_given_back_without_waiting_for_the_next_read():
    start = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    collapser = ReadCollapser(300)
    collapser.add(_read(start))
    assert collapser.expired(start + timedelta(seconds=299)) == []
    assert [r.count for r in collapser.expired(start + timedelta(seconds=300))] == [1]
    assert collapser.everything() == []


def test_a_joined_row_is_written_when_its_time_is_up_and_not_only_when_the_api_stops(make):
    build, headers, calls = make
    engine = build({**READS, "collapse_seconds": 1})
    engine.audit_requests.tick = 0.1
    with TestClient(engine.create_app()) as client:
        for _ in range(2):
            client.get(CREDENTIALS, headers=headers())
        time.sleep(1.6)
        assert [r.count for r in calls(engine)] == [2]


TRAIL = "/api/v1/audit/trail"
CLICKS = {"clicks": True, "pseudonym_key": "a-secret-key", "database": {"enabled": True}}


def step(kind="click", path="/inventory/nodes", **more) -> dict:
    return {"kind": kind, "path": path, **more}


def trail_rows(engine) -> list[AuditEvent]:
    session = next(engine.db.get_session())
    try:
        found = select(AuditEvent).where(AuditEvent.action.startswith("ui.")).order_by(AuditEvent.at)
        return list(session.exec(found))
    finally:
        session.close()


def test_the_trail_is_not_taken_unless_asked_for(make):
    build, headers, _ = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        assert client.get(TRAIL, headers=headers()).json() == {"enabled": False}
        refused = client.post(TRAIL, json={"events": [step()]}, headers={**headers(), "X-ACEX-Session": "tab-1"})
        assert refused.status_code == 404
    assert trail_rows(engine) == []


def test_a_step_is_recorded_with_who_as_a_pseudonym_the_session_and_the_page_without_its_query(make):
    build, headers, calls = make
    engine = build({**CLICKS, "changes": True, "reads": True, "collapse_seconds": 0})
    with TestClient(engine.create_app()) as client:
        sent = {**headers(sub="alice"), "X-ACEX-Session": "tab-1"}
        assert client.get(TRAIL, headers=sent).json() == {"enabled": True}
        added = client.post(
            TRAIL, json={"events": [step(path="/inventory/nodes?search=typed#x", label="Save")]}, headers=sent
        )
        assert added.status_code == 204
    (row,) = trail_rows(engine)
    assert (row.action, row.route, row.subject_label, row.session_id) == (
        "ui.click",
        "/inventory/nodes",
        "Save",
        "tab-1",
    )
    assert row.actor == pseudonym("a-secret-key", "alice")
    assert row.method is None and "typed" not in json.dumps(row.model_dump(mode="json"))
    # Neither asking about the trail nor sending it is a call of its own in the log.
    assert calls(engine) == []


def test_the_clicks_and_the_calls_of_a_session_are_listed_together_in_time_order(make):
    build, headers, _ = make
    engine = build({**CLICKS, "changes": True})
    with TestClient(engine.create_app()) as client:
        sent = {**headers(), "X-ACEX-Session": "tab-1"}
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers=sent)
        events = [step("page", age_ms=60_000), step("click", label="New credential", age_ms=30_000), step("error")]
        assert client.post(TRAIL, json={"events": events}, headers=sent).status_code == 204
    listed = AuditLog(engine.db).session_calls("tab-1").items
    assert [(e.kind, e.label, e.method) for e in listed] == [
        ("page", None, None),
        ("click", "New credential", None),
        ("call", None, "POST"),
        ("error", None, None),
    ]


def test_the_trail_does_not_show_among_the_entries_of_actions(make):
    build, headers, _ = make
    engine = build(CLICKS)
    with TestClient(engine.create_app()) as client:
        client.post(TRAIL, json={"events": [step()]}, headers={**headers(), "X-ACEX-Session": "tab-1"})
    log = AuditLog(engine.db)
    assert log.query().total == 0
    assert log.query(kind="trail").total == 1
    assert log.query(kind="calls").total == 0
    assert log.query(session_id="tab-1").total == 1


@pytest.mark.parametrize(
    ("body", "session", "expected"),
    [
        ({"events": [step()]}, None, 400),
        ({"events": [step()]}, "not an id!", 400),
        ({"events": []}, "tab-1", 422),
        ({"events": [step()] * 101}, "tab-1", 422),
        ({"events": [step(label="x" * 201)]}, "tab-1", 422),
        ({"events": [step("typed")]}, "tab-1", 422),
        ({"events": [step(age_ms=-1)]}, "tab-1", 422),
    ],
)
def test_a_batch_that_is_not_as_it_should_be_is_refused(make, body, session, expected):
    build, headers, _ = make
    engine = build(CLICKS)
    with TestClient(engine.create_app()) as client:
        sent = {**headers(), **({"X-ACEX-Session": session} if session else {})}
        assert client.post(TRAIL, json=body, headers=sent).status_code == expected
    assert trail_rows(engine) == []


def test_the_trail_of_an_excluded_client_is_not_recorded(make):
    build, headers, _ = make
    engine = build({**CLICKS, "exclude_clients": ["robot"]})
    with TestClient(engine.create_app()) as client:
        sent = {**headers(azp="robot"), "X-ACEX-Session": "tab-1"}
        assert client.post(TRAIL, json={"events": [step()]}, headers=sent).status_code == 204
    assert trail_rows(engine) == []


def test_the_retention_removes_old_steps_too(make):
    build, headers, _ = make
    engine = build(CLICKS)
    with TestClient(engine.create_app()) as client:
        client.post(TRAIL, json={"events": [step()]}, headers={**headers(), "X-ACEX-Session": "tab-1"})
    assert engine.audit_requests.database.purge(now=datetime.now(UTC) + timedelta(days=91)) == 1
    assert trail_rows(engine) == []


def test_the_trail_needs_a_place_to_be_kept(make):
    build, _, _ = make
    with pytest.raises(ValueError, match="where to keep what is recorded"):
        build({"clicks": True, "pseudonym_key": "k"}).create_app()


USAGE = "/api/v1/audit/usage"
ANALYST = {"resource_access": {"acex": {"roles": ["audit.read"]}}}


def kept(at, actor, method=None, route="/api/v1/nodes", status=200, action=None) -> AuditEvent:
    return AuditEvent(
        at=at,
        actor=actor,
        action=action or f"api.{method.lower()}",
        summary="",
        method=method,
        route=route,
        status=status if method else None,
    )


def with_rows(engine, rows):
    session = next(engine.db.get_session())
    try:
        session.add_all(rows)
        session.commit()
    finally:
        session.close()


def test_usage_counts_people_pages_and_functions_from_views_and_changes_but_not_reads(make):
    build, headers, _ = make
    engine = build({**ON, "clicks": True})
    monday = datetime(2026, 11, 30, 10, tzinfo=UTC)
    tuesday, next_monday = monday + timedelta(days=1), monday + timedelta(days=7)
    with_rows(
        engine,
        [
            kept(monday, "u-a", action="ui.page", route="/network/nodes/12"),
            kept(monday, "u-a", action="ui.page", route="/network/nodes/7"),
            kept(monday, "u-b", "POST", "/api/v1/operations/execute"),
            kept(tuesday, "u-a", action="ui.page", route="/network/sites"),
            kept(next_monday, "u-c", "POST", "/api/v1/operations/execute"),
            # None of these is a use: a read, a refused call, a click, an action's entry and a row without a person.
            kept(monday, "u-d", "GET"),
            kept(monday, "u-e", "POST", status=403),
            kept(monday, "u-f", action="ui.click", route="/network/nodes"),
            AuditEvent(at=monday, actor="alice", action="job.started", summary="job"),
            kept(tuesday, "unknown", "DELETE", "/api/v1/credentials/{name}"),
        ],
    )
    period = {"since": "2026-11-30T00:00:00Z", "until": "2026-12-08T00:00:00Z"}
    with TestClient(engine.create_app()) as client:
        found = client.get(USAGE, params=period, headers=headers(**ANALYST)).json()

    days = {d["start"]: d["users"] for d in found["users_per_day"]}
    assert len(days) == 8
    assert (days["2026-11-30"], days["2026-12-01"], days["2026-12-02"], days["2026-12-07"]) == (2, 1, 0, 1)
    assert [(w["start"], w["users"]) for w in found["users_per_week"]] == [("2026-11-30", 2), ("2026-12-07", 1)]
    assert [(p["page"], p["views"]) for p in found["pages"]] == [("/network/nodes/{id}", 2), ("/network/sites", 1)]
    assert [(f["method"], f["route"], f["count"]) for f in found["functions"]] == [
        ("POST", "/api/v1/operations/execute", 2),
        ("DELETE", "/api/v1/credentials/{name}", 1),
    ]
    assert (found["changes"], found["clicks"], found["users_counted"]) == (True, True, True)
    assert "u-a" not in json.dumps(found) and "alice" not in json.dumps(found)


def test_usage_says_what_it_cannot_count(make):
    build, headers, _ = make
    engine = build({"changes": True, "user_id": "none", "database": {"enabled": True}})
    with TestClient(engine.create_app()) as client:
        found = client.get(USAGE, headers=headers(**ANALYST)).json()
    assert (found["clicks"], found["users_counted"], found["pages"]) == (False, False, [])
    assert len(found["users_per_day"]) in (30, 31)


@pytest.mark.parametrize(
    "period",
    [
        {"since": "2026-12-02T00:00:00Z", "until": "2026-12-01T00:00:00Z"},
        {"since": "2025-01-01T00:00:00Z", "until": "2026-12-01T00:00:00Z"},
    ],
)
def test_usage_refuses_a_period_that_ends_before_it_starts_or_is_longer_than_a_year(make, period):
    build, headers, _ = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        assert client.get(USAGE, params=period, headers=headers(**ANALYST)).status_code == 422


def test_usage_is_only_there_with_the_database_target(make):
    build, headers, _ = make
    engine = build({"changes": True, "pseudonym_key": "k", "log": {"enabled": True}})
    with TestClient(engine.create_app()) as client:
        assert client.get(USAGE, headers=headers(**ANALYST)).status_code == 404
        assert client.get(USAGE + "/access", headers=headers(**ANALYST)).json() == {"available": False}


def test_asking_whether_there_are_statistics_is_not_a_read_of_the_session(make):
    build, headers, calls = make
    engine = build({**ON, "reads": True, "collapse_seconds": 0})
    with TestClient(engine.create_app()) as client:
        assert client.get(USAGE + "/access", headers=headers(**ANALYST)).json() == {"available": True}
    assert calls(engine) == []
