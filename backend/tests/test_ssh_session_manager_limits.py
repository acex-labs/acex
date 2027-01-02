"""What a session does when a node, an agent, the message broker or the audit log is not as it should be, and how long
what was typed is kept."""

import asyncio
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from acex.audit import AuditLog
from acex.ssh_sessions import SshSessionError, SshSessionManager
from acex.ssh_sessions import manager as manager_module
from acex.ssh_sessions import store as store_module
from acex.ssh_sessions.agent_queue import ask_agent
from acex.ssh_sessions.key_step import KeyStep
from amqp.exceptions import ConnectionForced, NotAllowed
from cryptography.fernet import Fernet
from kombu.transport import virtual
from test_ssh_session_proxy_mode import (
    PROXY,
    lines,
    manager_of,
    opened,
)
from test_ssh_session_proxy_mode import REQUEST as PROXY_REQUEST
from test_ssh_sessions import (
    FRESH,
    MEMORY,
    REQUEST,
    Ask,
    KeyLogin,
    KeyStepCheck,
    Nodes,
    Signer,
    audit_of,
    configured,
    database,
    key_token,
    manager,
    node,
    oidc,  # noqa: F401
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class TestTheAddressOfTheDevice:
    @pytest.mark.parametrize(
        "zone", ["eth0", "x;id>review", "$(id)", "`id`", "x y", "a]:22,10.9.9.9", "\n10.9.9.9", "-oProxyCommand=x"]
    )
    async def test_refuses_an_address_with_a_zone_and_signs_nothing(self, oidc, zone):  # noqa: F811
        signer = Signer()
        sessions = manager(node(address=f"fd00::1%{zone}"), signer, Ask())
        with pytest.raises(SshSessionError) as raised:
            await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == 409
        assert signer.asked == []

    def test_still_takes_a_plain_ipv6_address(self):
        assert SshSessionManager._target_of(node(address="fd00::5")) == "fd00::5:22"


class TestWaitingForTheAgent:
    @staticmethod
    def silent_agent(release: threading.Event):
        """An agent that does not answer until it is let go, as `ask_agent` sees it."""
        asked = []

        def ask(*args, **kwargs):
            asked.append(args[1])
            release.wait(20)
            return {"status": "ready"}

        ask.asked = asked
        return ask

    async def test_refuses_a_session_when_as_many_as_may_wait_for_the_agent_and_signs_nothing_for_it(self, oidc):  # noqa: F811
        release = threading.Event()
        ask, signer = self.silent_agent(release), Signer()
        sessions = manager(ask=ask, signer=signer)
        waiting = [
            asyncio.create_task(sessions.open(7, REQUEST, FRESH, "person-token", "key-token"))
            for _ in range(manager_module.MAX_WAITING_PER_AGENT)
        ]
        await asyncio.sleep(0.3)
        try:
            with pytest.raises(SshSessionError) as raised:
                await asyncio.wait_for(sessions.open(7, REQUEST, FRESH, "person-token", "key-token"), 2.0)
            assert raised.value.status == 503
            assert len(signer.asked) == manager_module.MAX_WAITING_PER_AGENT
        finally:
            release.set()
            await asyncio.gather(*waiting)

    async def test_leaves_the_threads_of_the_rest_of_the_api_free(self, oidc):  # noqa: F811
        """A request for a site whose agent does not answer must not take the threads that the audit writer, the job
        dispatcher and the session proxy's `attach` run in."""
        import os

        workers = min(32, (os.process_cpu_count() or 1) + 4)
        release = threading.Event()
        sessions = manager(ask=self.silent_agent(release))
        opening = [
            asyncio.create_task(sessions.open(7, REQUEST, FRESH, "person-token", "key-token"))
            for _ in range(workers + 2)
        ]
        await asyncio.sleep(0.5)
        try:
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 2.0) == "free"
        finally:
            release.set()
            await asyncio.gather(*opening, return_exceptions=True)

    async def test_has_room_again_when_the_agent_has_answered(self, oidc):  # noqa: F811
        release = threading.Event()
        sessions = manager(ask=self.silent_agent(release))
        waiting = [
            asyncio.create_task(sessions.open(7, REQUEST, FRESH, "person-token", "key-token"))
            for _ in range(manager_module.MAX_WAITING_PER_AGENT)
        ]
        await asyncio.sleep(0.3)
        release.set()
        await asyncio.gather(*waiting)
        assert (await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")).session_id

    async def test_keeps_the_place_of_a_caller_who_gave_up_until_the_thread_is_done(self, oidc):  # noqa: F811
        release = threading.Event()
        sessions = manager(ask=self.silent_agent(release))
        waiting = [
            asyncio.create_task(sessions.open(7, REQUEST, FRESH, "person-token", "key-token"))
            for _ in range(manager_module.MAX_WAITING_PER_AGENT)
        ]
        await asyncio.sleep(0.3)
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        with pytest.raises(SshSessionError) as raised:
            await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == 503
        release.set()
        for _ in range(50):
            await asyncio.sleep(0.05)
            if not sessions._waiting:
                break
        assert sessions._waiting == {}

    async def test_gives_the_place_back_when_vault_or_the_certificate_fails(self, oidc):  # noqa: F811
        signer = Signer(error=SshSessionError(502, "Vault said no"))
        sessions = manager(signer=signer)
        for _ in range(manager_module.MAX_WAITING_PER_AGENT + 2):
            with pytest.raises(SshSessionError, match="Vault said no"):
                await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        assert sessions._waiting == {}


class TestWhatIsWrittenDown:
    @pytest.mark.parametrize("error", [RuntimeError("anything else"), ValueError("or this")])
    async def test_writes_down_a_session_that_fails_in_a_way_nobody_foresaw(self, oidc, error, caplog):  # noqa: F811
        signer = Signer()
        sessions = manager(signer=signer, ask=Ask(error))
        with caplog.at_level(logging.ERROR, logger="acex.ssh_sessions"), pytest.raises(type(error)):
            await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        [(actor, action, _, _, label, summary)] = audit_of(sessions)
        assert (actor, action, label) == ("alice", "ssh_session.failed", "sw1")
        assert "nobody foresaw" in summary
        assert any("nobody foresaw" in record.getMessage() for record in caplog.records)

    @pytest.mark.parametrize(
        "error",
        [
            NotAllowed("Connection.open: (530) NOT_ALLOWED - vhost sessions not found", (10, 40), "Connection.open"),
            ConnectionForced("(320) CONNECTION_FORCED - broker forced connection closure", (0, 0), "Connection.close"),
        ],
    )
    def test_answers_502_for_an_error_of_the_connection_to_the_message_broker(self, monkeypatch, error):
        def refuse(self):
            raise error

        monkeypatch.setattr(virtual.Transport, "establish_connection", refuse)
        broker = SimpleNamespace(**vars(MEMORY), vhost="sessions")
        with pytest.raises(SshSessionError) as raised:
            ask_agent(broker, "site-a", "s-broken", "cert line", 1)
        assert raised.value.status == 502
        assert "vhost sessions" in str(raised.value)

    async def test_does_not_hand_out_a_session_whose_line_in_the_audit_log_cannot_be_written(self, oidc):  # noqa: F811
        class Broken(AuditLog):
            def record(self, *args, **kwargs):
                raise RuntimeError("the database is away")

        db = database()
        sessions = SshSessionManager(configured(), db, Broken(db), Nodes(node()), Signer(), Ask(), KeyStepCheck())
        with pytest.raises(SshSessionError) as raised:
            await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == 503
        assert "audit" in str(raised.value)

    async def test_ends_a_session_for_the_proxy_whose_line_in_the_audit_log_cannot_be_written(self, oidc):  # noqa: F811
        class Broken(AuditLog):
            def record(self, *args, **kwargs):
                raise RuntimeError("the database is away")

        db = database()
        sessions = manager_of(db=db)
        sessions.audit = Broken(db)
        with pytest.raises(SshSessionError):
            await sessions.open(7, PROXY_REQUEST, FRESH, "person-token", "key-token")
        [only] = sessions.store.list(actor=None, node_id=None, since=None, limit=10, offset=0).items
        assert only.close_reason == "audit_unavailable"

    async def test_writes_down_and_logs_a_key_login_of_another_person(self, oidc, caplog):  # noqa: F811
        db = database()
        sessions = SshSessionManager(
            configured(),
            db,
            AuditLog(db),
            Nodes(node()),
            Signer(),
            Ask(),
            KeyStep(configured(), KeyLogin().transport()),
        )
        with caplog.at_level(logging.WARNING, logger="acex.ssh_sessions"), pytest.raises(SshSessionError) as raised:
            await sessions.open(7, REQUEST, FRESH, "person-token", key_token(email="bob@example.org"))
        assert raised.value.status == 403
        [(actor, action, _, _, label, summary)] = audit_of(sessions)
        assert (actor, action, label) == ("alice", "ssh_session.refused", "sw1")
        assert "another person" in summary
        assert any("was refused a session" in record.getMessage() for record in caplog.records)

    async def test_does_not_write_down_the_401_that_starts_every_session(self, oidc):  # noqa: F811
        db = database()
        sessions = SshSessionManager(
            configured(),
            db,
            AuditLog(db),
            Nodes(node()),
            Signer(),
            Ask(),
            KeyStep(configured(), KeyLogin().transport()),
        )
        with pytest.raises(SshSessionError) as raised:
            await sessions.open(7, REQUEST, FRESH, "person-token", None)
        assert raised.value.status == 401
        assert audit_of(sessions) == []


class TestWhatIsAskedOfTheNodeBeforeTheKeyLogin:
    async def test_says_that_the_site_has_no_agent_before_the_person_is_asked_to_use_their_security_key(
        self,
        oidc,  # noqa: F811
    ):
        db = database()
        sessions = SshSessionManager(
            configured(),
            db,
            AuditLog(db),
            Nodes(node(site="annex")),
            Signer(),
            Ask(),
            KeyStep(configured(), KeyLogin().transport()),
        )
        with pytest.raises(SshSessionError) as raised:
            await sessions.open(7, REQUEST, FRESH, "person-token", None)
        assert raised.value.status == 409
        assert "agent" in str(raised.value)


class TestHowLongTheLinesAreKept:
    @staticmethod
    def make_old(sessions, *session_ids):
        with sessions.store._session() as session:
            for session_id in session_ids:
                row = sessions.store._row(session, session_id)
                row.opened_at = datetime.now(UTC) - timedelta(days=200)
            session.commit()

    async def test_removes_old_sessions_a_batch_at_a_time(self, oidc, monkeypatch):  # noqa: F811
        monkeypatch.setattr(store_module, "PURGE_BATCH", 2)
        sessions = manager_of()
        old = [await opened(sessions) for _ in range(5)]
        new = await opened(sessions)
        await sessions.attach(new.session_id, PROXY)
        sessions.record(new.session_id, lines("show version"))
        for session in old:
            await sessions.attach(session.session_id, PROXY)
            sessions.record(session.session_id, lines("old line"))
        self.make_old(sessions, *(session.session_id for session in old))

        assert sessions.store.purge(90) == 5
        assert sessions.store.get(new.session_id).commands == 1
        assert [item.line for item in sessions.store.commands(new.session_id).items] == ["show version"]
        for session in old:
            with pytest.raises(SshSessionError):
                sessions.store.get(session.session_id)

    async def test_removes_them_on_its_own_in_a_thread_of_its_own_and_not_from_opening_one(
        self,
        oidc,  # noqa: F811
        monkeypatch,
    ):
        monkeypatch.setattr(manager_module, "PURGE_EVERY", 0.05)
        sessions = manager_of()
        first = await opened(sessions)
        self.make_old(sessions, first.session_id)
        threads = []
        real_purge = sessions.store.purge

        def purge(days, now=None):
            threads.append(threading.current_thread())
            return real_purge(days, now)

        sessions.store.purge = purge
        sessions.start()
        try:
            for _ in range(100):
                await asyncio.sleep(0.05)
                if threads and threads[-1] is not threading.main_thread():
                    with pytest.raises(SshSessionError):
                        sessions.store.get(first.session_id)
                    break
        finally:
            sessions.stop()
        assert threads
        assert all(thread is not threading.main_thread() for thread in threads)

    async def test_does_not_purge_when_a_session_is_opened(self, oidc):  # noqa: F811
        sessions = manager_of()
        called = []
        sessions.store.purge = lambda *args, **kwargs: called.append(1) or 0
        await opened(sessions)
        assert called == []


class TestTheApiRemovesOldLinesByItself:
    def test_removes_the_sessions_older_than_the_retention_when_it_starts_and_when_it_stops_it_stops(
        self, tmp_path, monkeypatch
    ):
        from acex.automation_engine.automationengine import AutomationEngine
        from acex.database import Connection
        from acex.settings import Settings
        from fastapi.testclient import TestClient

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ACEX_CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode())
        engine = AutomationEngine(db_connection=Connection(), settings=Settings(dev=True))
        engine.db.create_tables()
        store = engine.ssh_sessions.store
        soon = datetime.now(UTC) + timedelta(minutes=10)
        for session_id in ("old-1", "new-1"):
            store.create(session_id, "alice", 7, "sw1", "site-a", "10.1.2.3:22", "proxy", soon)
        with store._session() as session:
            store._row(session, "old-1").opened_at = datetime.now(UTC) - timedelta(days=200)
            session.commit()

        with TestClient(engine.create_app()):
            for _ in range(100):
                try:
                    store.get("old-1")
                except SshSessionError:
                    break
                time.sleep(0.05)
            with pytest.raises(SshSessionError):
                store.get("old-1")
            assert store.get("new-1").actor == "alice"
            assert engine.ssh_sessions._purger is not None
        assert engine.ssh_sessions._purger is None
