"""What the session proxy asks of the API: take a session, write the lines typed, say it is over."""

import json
from datetime import UTC, datetime

import httpx
import respx
from acex_client.auth import NullAuthProvider
from acex_client.http import RestClient
from acex_client.resources.operations.ssh_sessions import SshSessions
from acex_devkit.models.ssh_session import SshSessionClose, SshSessionRecord, SshSessionRecords

BASE = "http://test/api/v1/operations/ssh_sessions"
SID = "a" * 32
INFO = {
    "session_id": SID,
    "actor": "alice",
    "node_id": 7,
    "hostname": "sw1",
    "agent_id": "site-a",
    "target": "10.1.2.3:22",
    "mode": "proxy",
    "opened_at": "2027-01-01T10:00:00Z",
    "expires_at": "2027-01-01T10:30:00Z",
    "attached_at": None,
    "closed_at": None,
    "close_reason": None,
    "commands": 0,
}


def sessions() -> SshSessions:
    return SshSessions(RestClient("http://test/api/v1", NullAuthProvider(), timeout=5.0))


@respx.mock
def test_takes_a_session_and_gets_the_login():
    respx.post(f"{BASE}/{SID}/attach").mock(
        return_value=httpx.Response(
            200,
            json={
                "session_id": SID,
                "actor": "alice",
                "node_id": 7,
                "hostname": "sw1",
                "target": "10.1.2.3:22",
                "expires_at": "2027-01-01T10:30:00Z",
                "login": {
                    "credential_id": 3,
                    "credential_name": "switch-login",
                    "credential_type": "userpass",
                    "username": "admin",
                    "password": "device-secret",
                },
            },
        )
    )
    taken = sessions().attach(session_id=SID)
    assert (taken.actor, taken.target, taken.login.username, taken.login.password) == (
        "alice",
        "10.1.2.3:22",
        "admin",
        "device-secret",
    )


@respx.mock
def test_writes_the_lines_and_hears_how_far_they_are_stored():
    route = respx.post(f"{BASE}/{SID}/records").mock(return_value=httpx.Response(200, json={"stored_up_to": 2}))
    at = datetime(2027, 1, 1, 10, 1, tzinfo=UTC)
    payload = SshSessionRecords(
        records=[SshSessionRecord(seq=1, at=at, line="show version"), SshSessionRecord(seq=2, at=at, line="exit")]
    )
    assert sessions().record(SID, payload).stored_up_to == 2
    sent = json.loads(route.calls.last.request.content)
    assert [r["line"] for r in sent["records"]] == ["show version", "exit"]


@respx.mock
def test_says_why_the_session_is_over():
    route = respx.post(f"{BASE}/{SID}/close").mock(
        return_value=httpx.Response(200, json={**INFO, "close_reason": "person_left"})
    )
    closed = sessions().close(session_id=SID, payload=SshSessionClose(reason="person_left"))
    assert closed.close_reason == "person_left"
    assert json.loads(route.calls.last.request.content) == {"reason": "person_left"}


@respx.mock
def test_lists_sessions_and_reads_their_lines():
    respx.get(BASE).mock(return_value=httpx.Response(200, json={"items": [INFO], "total": 1}))
    respx.get(f"{BASE}/{SID}/commands").mock(
        return_value=httpx.Response(
            200,
            json={
                "session_id": SID,
                "items": [{"seq": 1, "at": "2027-01-01T10:01:00Z", "line": "show version"}],
                "total": 1,
            },
        )
    )
    assert sessions().sessions(actor="alice").total == 1
    assert sessions().commands(session_id=SID).items[0].line == "show version"
