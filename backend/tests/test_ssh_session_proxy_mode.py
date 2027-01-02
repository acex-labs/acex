"""A session that ends in the session proxy: the node has a stored login, the certificate says so, and the proxy, not
the person, takes the session once, uses the login, writes what is typed and closes it."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from acex.api import auth
from acex.api.routers import ssh_sessions as ssh_sessions_router
from acex.audit import AuditLog
from acex.ssh_sessions import SshSessionError, SshSessionManager
from acex.ssh_sessions.store import SshSessionStore
from acex_devkit.models.ssh_session import SshSessionRecord, SshSessionRequest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_ssh_sessions import (
    EXTENSION,
    FRESH,
    KEYCLOAK_CLAIMS,
    PUBLIC_KEY,
    Ask,
    KeyStepCheck,
    Nodes,
    audit_of,
    configured,
    database,
    make_certificate,
    node,
    oidc,  # noqa: F401
)

pytestmark = pytest.mark.anyio

MODE_EXTENSION = "session-mode"
PROXY_KEY = "ssh-ed25519 AAAAproxy"
PROXY = {"preferred_username": "session-proxy"}
OPEN = "/api/v1/inventory/node_instances/7/ssh_sessions"
BASE = "/api/v1/operations/ssh_sessions"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def proxy_settings(**changes):
    return configured(mode_extension=MODE_EXTENSION, proxy_host_key=PROXY_KEY, **changes)


def with_credentials(*refs, **changes):
    found = node(**changes)
    found.credentials = [SimpleNamespace(id=i, name=n, credential_type=t) for i, n, t in refs]
    return found


def a_node(**changes):
    return with_credentials((3, "switch-login", "userpass"), **changes)


class ProxySigner:
    """Signs as Vault does for a session through the proxy, and keeps what it was asked."""

    def __init__(self, with_mode=True):
        self.with_mode = with_mode
        self.asked: list[dict] = []

    async def sign(self, key_token, public_key, principal, target, ttl_seconds=None, extensions=None):
        self.asked.append({"principal": principal, "target": target, "ttl": ttl_seconds, "extensions": extensions})
        items = {EXTENSION: target}
        if self.with_mode:
            items.update(extensions or {})
        return make_certificate((principal,), items, valid_before=time.time() + (ttl_seconds or 600))


class Store:
    """The credential store: the fields of the credential asked for, or the error of a store that cannot be reached."""

    def __init__(self, fields=None, error=None):
        self.fields = fields or {"username": "admin", "password": "device-secret"}
        self.error = error
        self.asked: list[int] = []

    def get_secret(self, credential_id):
        self.asked.append(credential_id)
        if self.error:
            raise self.error
        return SimpleNamespace(id=credential_id, fields=self.fields)


def manager_of(found=None, signer=None, settings=None, store=None, db=None):
    db = db or database()
    store = store if store is not None else Store()
    return SshSessionManager(
        settings or proxy_settings(),
        db,
        AuditLog(db),
        Nodes(found if found is not None else a_node()),
        signer or ProxySigner(),
        Ask(),
        KeyStepCheck(),
        credentials=lambda: store,
    )


REQUEST = SshSessionRequest(public_key=PUBLIC_KEY)


async def opened(manager, request=REQUEST):
    return await manager.open(7, request, FRESH, "person-token", "key-token")


class TestWhichModeASessionGets:
    async def test_goes_through_the_proxy_when_it_is_set_up_and_the_node_has_a_login(self, oidc):  # noqa: F811
        signer = ProxySigner()
        manager = manager_of(signer=signer)
        session = await opened(manager)
        assert session.mode == "proxy"
        assert session.proxy_host_key == PROXY_KEY
        assert manager.store.get(session.session_id).actor == "alice"

    async def test_asks_vault_for_the_mode_extension_and_the_longer_life_of_a_proxied_session(self, oidc):  # noqa: F811
        signer = ProxySigner()
        await opened(manager_of(signer=signer, settings=proxy_settings(proxy_certificate_ttl_seconds=1500)))
        [asked] = signer.asked
        assert asked["extensions"] == {MODE_EXTENSION: "proxy"}
        assert asked["ttl"] == 1500

    async def test_keeps_the_certificate_of_a_tunnel_as_it_was(self, oidc):  # noqa: F811
        signer = ProxySigner()
        session = await opened(manager_of(signer=signer, settings=configured()))
        assert session.mode == "tunnel"
        assert session.proxy_host_key is None
        [asked] = signer.asked
        assert asked["extensions"] is None
        assert asked["ttl"] is None

    async def test_is_a_tunnel_for_a_node_without_a_stored_login(self, oidc):  # noqa: F811
        session = await opened(manager_of(with_credentials((4, "community", "snmp_community"))))
        assert session.mode == "tunnel"

    async def test_is_a_tunnel_when_the_person_asks_for_one(self, oidc):  # noqa: F811
        session = await opened(manager_of(), SshSessionRequest(public_key=PUBLIC_KEY, mode="tunnel"))
        assert session.mode == "tunnel"

    async def test_refuses_the_proxy_when_it_is_asked_for_and_cannot_be_had(self, oidc):  # noqa: F811
        ask = SshSessionRequest(public_key=PUBLIC_KEY, mode="proxy")
        with pytest.raises(SshSessionError) as not_set_up:
            await opened(manager_of(settings=configured()), ask)
        assert not_set_up.value.status == 409
        assert "ACEX_SSH_SESSIONS_MODE_EXTENSION" in str(not_set_up.value)
        with pytest.raises(SshSessionError) as no_login:
            await opened(manager_of(with_credentials()), ask)
        assert no_login.value.status == 409

    async def test_takes_the_password_login_before_a_key_login(self, oidc):  # noqa: F811
        found = with_credentials((9, "key", "ssh_key"), (5, "pass", "userpass"), (6, "other", "userpass"))
        store = Store()
        manager = manager_of(found, store=store)
        session = await opened(manager)
        await manager.attach(session.session_id, PROXY)
        assert store.asked == [5]

    async def test_refuses_a_certificate_that_does_not_say_it_is_for_the_proxy(self, oidc):  # noqa: F811
        with pytest.raises(SshSessionError) as refused:
            await opened(manager_of(signer=ProxySigner(with_mode=False)))
        assert refused.value.status == 502
        assert MODE_EXTENSION in str(refused.value)

    async def test_does_not_keep_a_session_that_is_only_a_tunnel(self, oidc):  # noqa: F811
        manager = manager_of(settings=configured())
        session = await opened(manager)
        with pytest.raises(SshSessionError) as gone:
            manager.store.get(session.session_id)
        assert gone.value.status == 404

    async def test_writes_in_the_audit_log_that_it_ends_in_the_proxy(self, oidc):  # noqa: F811
        manager = manager_of()
        await opened(manager)
        [(_, action, *_, summary)] = audit_of(manager)
        assert action == "ssh_session.opened"
        assert "session proxy" in summary


class TestTakingASession:
    async def test_gives_the_proxy_who_it_is_for_the_device_and_the_login(self, oidc):  # noqa: F811
        manager = manager_of()
        session = await opened(manager)
        taken = await manager.attach(session.session_id, PROXY)
        assert (taken.actor, taken.hostname, taken.target) == ("alice", "sw1", "10.1.2.3:22")
        assert taken.node_id == 7
        assert taken.expires_at == session.expires_at
        assert (taken.login.credential_id, taken.login.credential_name) == (3, "switch-login")
        assert (taken.login.username, taken.login.password) == ("admin", "device-secret")
        assert taken.login.private_key is None

    async def test_gives_a_key_login_its_key_and_passphrase(self, oidc):  # noqa: F811
        fields = {"username": "admin", "private_key": "-----KEY-----", "passphrase": "pp"}
        manager = manager_of(with_credentials((3, "key", "ssh_key")), store=Store(fields))
        taken = await manager.attach((await opened(manager)).session_id, PROXY)
        assert (taken.login.private_key, taken.login.passphrase, taken.login.password) == ("-----KEY-----", "pp", None)

    async def test_can_be_taken_only_once(self, oidc):  # noqa: F811
        manager = manager_of()
        session = await opened(manager)
        await manager.attach(session.session_id, PROXY)
        with pytest.raises(SshSessionError) as again:
            await manager.attach(session.session_id, PROXY)
        assert again.value.status == 409

    async def test_gives_the_login_to_one_of_two_that_ask_at_once(self, oidc, tmp_path):  # noqa: F811
        manager = manager_of(db=database(tmp_path / "sessions.db"))
        session = await opened(manager)
        results = await asyncio.gather(
            manager.attach(session.session_id, PROXY),
            manager.attach(session.session_id, {"actor": "another-proxy", "preferred_username": "another-proxy"}),
            return_exceptions=True,
        )
        assert sum(1 for r in results if not isinstance(r, Exception)) == 1

    async def test_is_refused_to_the_person_the_session_is_for_and_no_login_is_fetched(self, oidc):  # noqa: F811
        store = Store()
        manager = manager_of(store=store)
        session = await opened(manager)
        with pytest.raises(SshSessionError) as refused:
            await manager.attach(session.session_id, FRESH)
        assert refused.value.status == 403
        assert store.asked == []

    async def test_refuses_a_session_that_does_not_exist_has_run_out_or_has_ended(self, oidc):  # noqa: F811
        manager = manager_of()
        with pytest.raises(SshSessionError) as unknown:
            await manager.attach("nope", PROXY)
        assert unknown.value.status == 404

        session = await opened(manager)
        with pytest.raises(SshSessionError) as expired:
            manager.store.check_free(session.session_id, now=datetime.now(UTC) + timedelta(hours=2))
        assert expired.value.status == 410

        manager.close(session.session_id, "person_left", PROXY)
        with pytest.raises(SshSessionError) as ended:
            await manager.attach(session.session_id, PROXY)
        assert ended.value.status == 409

    async def test_leaves_the_session_free_when_the_login_cannot_be_read(self, oidc):  # noqa: F811
        store = Store(error=HTTPException(status_code=503, detail="Vault unreachable: down"))
        manager = manager_of(store=store)
        session = await opened(manager)
        with pytest.raises(SshSessionError) as refused:
            await manager.attach(session.session_id, PROXY)
        assert refused.value.status == 503
        assert "Vault unreachable" in str(refused.value)
        store.error = None
        assert (await manager.attach(session.session_id, PROXY)).login.username == "admin"

    async def test_refuses_a_login_that_has_no_user_or_no_secret(self, oidc):  # noqa: F811
        for fields in ({"username": "", "password": "x"}, {"username": "admin", "password": ""}):
            manager = manager_of(store=Store(fields))
            with pytest.raises(SshSessionError) as refused:
                await manager.attach((await opened(manager)).session_id, PROXY)
            assert refused.value.status == 409

    async def test_refuses_when_the_node_lost_its_login_after_the_session_was_opened(self, oidc):  # noqa: F811
        found = a_node()
        manager = manager_of(found)
        session = await opened(manager)
        found.credentials = []
        with pytest.raises(SshSessionError) as refused:
            await manager.attach(session.session_id, PROXY)
        assert refused.value.status == 409

    async def test_writes_who_took_the_session_and_which_login_was_used_and_never_its_value(self, oidc):  # noqa: F811
        manager = manager_of()
        session = await opened(manager)
        await manager.attach(session.session_id, PROXY)
        lines = audit_of(manager)
        actions = [line[1] for line in lines]
        assert "ssh_session.attached" in actions
        [used] = [line for line in lines if line[1] == "credential.checked_out"]
        assert used[0] == "session-proxy"
        assert used[2:5] == ("credential", "3", "switch-login")
        assert "device-secret" not in " ".join(line[5] for line in lines)

    async def test_hands_out_no_login_that_cannot_be_written_down(self, oidc):  # noqa: F811
        manager = manager_of()
        session = await opened(manager)

        def broken(*args, **kwargs):
            raise RuntimeError("the audit table is gone")

        manager.audit.record = broken
        with pytest.raises(SshSessionError) as refused:
            await manager.attach(session.session_id, PROXY)
        assert refused.value.status == 503
        assert manager.store.get(session.session_id).close_reason == "audit_unavailable"

    async def test_has_no_login_to_give_without_a_credential_store(self, oidc):  # noqa: F811
        manager = manager_of()
        manager.credentials = lambda: None
        session = await opened(manager)
        with pytest.raises(SshSessionError) as refused:
            await manager.attach(session.session_id, PROXY)
        assert refused.value.status == 503


def lines(*texts, start=1):
    now = datetime.now(UTC)
    return [SshSessionRecord(seq=start + i, at=now, line=t) for i, t in enumerate(texts)]


class TestWhatIsTyped:
    async def taken(self):
        manager = manager_of()
        session = await opened(manager)
        await manager.attach(session.session_id, PROXY)
        return manager, session.session_id

    async def test_stores_the_lines_and_says_how_far_they_are_stored(self, oidc):  # noqa: F811
        manager, sid = await self.taken()
        assert manager.record(sid, lines("show version", "show ip route")) == 2
        assert [c.line for c in manager.commands(sid, 0, 100, "boss").items] == ["show version", "show ip route"]

    async def test_keeps_a_line_that_is_sent_again_as_it_was(self, oidc):  # noqa: F811
        manager, sid = await self.taken()
        manager.record(sid, lines("first", "second"))
        assert manager.record(sid, lines("CHANGED", "second", "third")) == 3
        assert [c.line for c in manager.commands(sid, 0, 100, "boss").items] == ["first", "second", "third"]
        assert manager.store.get(sid).commands == 3

    async def test_says_where_the_gap_is_when_a_batch_went_missing(self, oidc):  # noqa: F811
        manager, sid = await self.taken()
        manager.record(sid, lines("one"))
        assert manager.record(sid, lines("three", "four", start=3)) == 1
        assert manager.record(sid, lines("two", start=2)) == 4

    async def test_takes_no_lines_for_a_session_nobody_has_taken(self, oidc):  # noqa: F811
        manager = manager_of()
        session = await opened(manager)
        with pytest.raises(SshSessionError) as refused:
            manager.record(session.session_id, lines("show version"))
        assert refused.value.status == 409

    async def test_pages_through_the_lines(self, oidc):  # noqa: F811
        manager, sid = await self.taken()
        manager.record(sid, lines(*[f"line {i}" for i in range(1, 6)]))
        page = manager.commands(sid, after=2, limit=2, reader="boss")
        assert [c.seq for c in page.items] == [3, 4]
        assert page.total == 3

    async def test_writes_to_the_audit_log_that_the_lines_were_read(self, oidc):  # noqa: F811
        manager, sid = await self.taken()
        manager.commands(sid, 0, 100, "boss")
        [read] = [line for line in audit_of(manager) if line[1] == "ssh_session.reviewed"]
        assert read[0] == "boss"
        assert "alice" in read[5]


class TestEndingASession:
    async def test_writes_why_it_ended_once(self, oidc):  # noqa: F811
        manager = manager_of()
        session = await opened(manager)
        await manager.attach(session.session_id, PROXY)
        manager.record(session.session_id, lines("show version"))
        manager.close(session.session_id, "person_left", PROXY)
        manager.close(session.session_id, "device_closed", PROXY)
        closed = [line for line in audit_of(manager) if line[1] == "ssh_session.closed"]
        assert len(closed) == 1
        assert "person_left" in closed[0][5]
        assert "1 lines typed" in closed[0][5]
        assert manager.store.get(session.session_id).close_reason == "person_left"

    async def test_can_end_a_session_that_was_never_taken(self, oidc):  # noqa: F811
        manager = manager_of()
        session = await opened(manager)
        assert manager.close(session.session_id, "expired", PROXY).closed_at is not None


class TestHowLongTheLinesAreKept:
    async def test_removes_old_sessions_with_their_lines_and_leaves_the_rest(self, oidc):  # noqa: F811
        manager = manager_of()
        old = await opened(manager)
        await manager.attach(old.session_id, PROXY)
        manager.record(old.session_id, lines("show version"))
        new = await opened(manager)

        removed = manager.store.purge(90, now=datetime.now(UTC) + timedelta(days=89))
        assert removed == 0
        removed = manager.store.purge(90, now=datetime.now(UTC) + timedelta(days=91))
        assert removed == 2
        for sid in (old.session_id, new.session_id):
            with pytest.raises(SshSessionError):
                manager.store.get(sid)

    def test_purges_at_most_once_in_a_while(self):
        db = database()
        store = SshSessionStore(db)
        calls = []
        store.purge = lambda days, now=None: calls.append(days) or 0
        store.purge_now_and_then(90, clock=1000.0)
        store.purge_now_and_then(90, clock=1001.0)
        store.purge_now_and_then(90, clock=1000.0 + 3601)
        assert calls == [90, 90]


class TestTheRoutes:
    @pytest.fixture
    def client(self, oidc):  # noqa: F811
        sessions = manager_of()
        app = FastAPI()
        app.include_router(ssh_sessions_router.create_router(SimpleNamespace(ssh_sessions=sessions)))
        claims = dict(PROXY, realm_access={"roles": ["operations.session.serve"]})
        app.dependency_overrides[auth.get_current_user] = lambda: claims
        app.dependency_overrides[auth.get_bearer_token] = lambda: "person-token"
        client = TestClient(app)
        client.claims = claims
        client.sessions = sessions
        return client

    def open(self, client):
        person = dict(FRESH)
        client.app.dependency_overrides[auth.get_current_user] = lambda: person
        body = client.post(OPEN, json={"public_key": PUBLIC_KEY}).json()
        client.app.dependency_overrides[auth.get_current_user] = lambda: client.claims
        return body

    def test_takes_the_session_records_and_closes_it(self, client):
        session = self.open(client)
        sid = session["session_id"]
        assert session["mode"] == "proxy"
        taken = client.post(f"{BASE}/{sid}/attach")
        assert taken.status_code == 200
        assert taken.json()["login"]["password"] == "device-secret"
        body = {"records": [{"seq": 1, "at": datetime.now(UTC).isoformat(), "line": "show version"}]}
        assert client.post(f"{BASE}/{sid}/records", json=body).json() == {"stored_up_to": 1}
        closed = client.post(f"{BASE}/{sid}/close", json={"reason": "person_left"})
        assert closed.status_code == 200
        assert closed.json()["close_reason"] == "person_left"
        assert client.post(f"{BASE}/{sid}/attach").status_code == 409

    def test_answers_why_a_session_cannot_be_taken(self, client):
        assert client.post(f"{BASE}/unknown/attach").status_code == 404

    def test_refuses_more_lines_in_a_call_than_it_takes(self, client):
        sid = self.open(client)["session_id"]
        client.post(f"{BASE}/{sid}/attach")
        at = datetime.now(UTC).isoformat()
        many = {"records": [{"seq": i, "at": at, "line": "x"} for i in range(1, 202)]}
        assert client.post(f"{BASE}/{sid}/records", json=many).status_code == 422

    def test_hands_the_login_only_to_a_caller_who_holds_the_permission_in_every_mode(self, client):
        sid = self.open(client)["session_id"]
        for mode in ("off", "log", "enforce"):
            auth.configure_authorization("off", KEYCLOAK_CLAIMS, mode)
            try:
                client.claims["realm_access"] = {"roles": ["operations.session"]}
                refused = client.post(f"{BASE}/{sid}/attach")
                assert refused.status_code == 403, mode
                assert "operations.session.serve" in refused.json()["detail"]
            finally:
                auth.configure_authorization("off", KEYCLOAK_CLAIMS)
        client.claims["realm_access"] = {"roles": ["operations.session.serve"]}
        assert client.post(f"{BASE}/{sid}/attach").status_code == 200

    @pytest.mark.parametrize(
        "role", ["operations.*", "operations.session.*", "*.read", "*.write", "operations.session"]
    )
    def test_hands_the_login_to_no_role_that_people_hold_for_an_area(self, client, role):
        sid = self.open(client)["session_id"]
        client.claims["realm_access"] = {"roles": [role]}
        refused = client.post(f"{BASE}/{sid}/attach")
        assert refused.status_code == 403, f"a caller with the role {role} was answered {refused.status_code}"
        assert client.post(f"{BASE}/{sid}/records", json={"records": []}).status_code == 403
        assert client.post(f"{BASE}/{sid}/close", json={"reason": "idle"}).status_code == 403
        client.claims["realm_access"] = {"roles": ["*.serve"]}
        assert client.post(f"{BASE}/{sid}/attach").status_code == 200

    def test_refuses_the_person_the_session_is_for_even_when_they_hold_the_permission(self, client):
        sid = self.open(client)["session_id"]
        person = dict(FRESH, realm_access={"roles": ["operations.session.serve"]})
        client.app.dependency_overrides[auth.get_current_user] = lambda: person
        assert client.post(f"{BASE}/{sid}/attach").status_code == 403

    def test_lets_a_reviewer_read_the_sessions_and_their_lines(self, client):
        sid = self.open(client)["session_id"]
        client.post(f"{BASE}/{sid}/attach")
        body = {"records": [{"seq": 1, "at": datetime.now(UTC).isoformat(), "line": "show version"}]}
        client.post(f"{BASE}/{sid}/records", json=body)

        auth.configure_authorization("off", KEYCLOAK_CLAIMS, "enforce")
        try:
            assert client.get(BASE).status_code == 403
            client.claims["realm_access"] = {"roles": ["operations.session.review"]}
            listed = client.get(BASE).json()
            assert listed["total"] == 1
            assert listed["items"][0]["commands"] == 1
            commands = client.get(f"{BASE}/{sid}/commands").json()
            assert [c["line"] for c in commands["items"]] == ["show version"]
            assert client.get(f"{BASE}/unknown/commands").status_code == 404
        finally:
            auth.configure_authorization("off", KEYCLOAK_CLAIMS)
