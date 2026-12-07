import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from acex.api import auth
from acex.audit import RequestRecord
from acex.audit.requests import DatabaseTarget, pseudonym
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
READER = {"sub": "alice", "resource_access": {"acex": {"roles": ["credentials.reveal"]}}}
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
        body = {"iss": ISSUER, "aud": "acex", "sub": "someone", **claims}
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


def test_a_session_id_that_is_not_one_is_dropped(make):
    build, headers, calls = make
    engine = build(ON)
    with TestClient(engine.create_app()) as client:
        client.post(CREDENTIALS, json=NEW_CREDENTIAL, headers={**headers(), "X-ACEX-Session": "bad id; drop table"})
    assert calls(engine)[0].session_id is None


def test_the_api_does_not_start_on_settings_that_would_record_nothing(make):
    build, _, _ = make
    with pytest.raises(ValueError, match="where to keep the calls"):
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
