import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import asyncssh
import httpx
import pytest
import respx
from acex_client.exceptions import AcexConnectionError, AcexHTTPError
from acex_devkit.models.ssh_session import SshSessionAttach, SshSessionLogin, SshSessionRecord
from acex_session_proxy import device
from acex_session_proxy.api import ApiUnavailable, AttachRefused, SessionApi
from acex_session_proxy.settings import ProxySettings


def client_with(**calls):
    return SimpleNamespace(operations=SimpleNamespace(ssh_sessions=SimpleNamespace(**calls)))


class TestTheApi:
    async def should_take_a_session(self):
        attach = object()
        api = SessionApi(client_with(attach=lambda *, session_id: attach), 5)
        assert await api.attach("s") is attach

    @pytest.mark.parametrize(
        ("status", "text"),
        [(403, "not allowed"), (404, "no such session"), (409, "already been used"), (410, "has ended")],
    )
    async def should_turn_a_refusal_into_words_a_person_can_read(self, status, text):
        def attach(*, session_id):
            raise AcexHTTPError(status, "body with a secret")

        with pytest.raises(AttachRefused, match=text) as refused:
            await SessionApi(client_with(attach=attach), 5).attach("s")
        assert "secret" not in str(refused.value)

    async def should_call_a_server_error_unavailable(self):
        def attach(*, session_id):
            raise AcexHTTPError(503, "down")

        with pytest.raises(ApiUnavailable):
            await SessionApi(client_with(attach=attach), 5).attach("s")

    async def should_call_a_lost_connection_unavailable(self):
        def attach(*, session_id):
            raise AcexConnectionError("no route")

        with pytest.raises(ApiUnavailable):
            await SessionApi(client_with(attach=attach), 5).attach("s")

    async def should_give_up_on_a_call_that_takes_too_long(self):
        import time

        def attach(*, session_id):
            time.sleep(1)

        with pytest.raises(ApiUnavailable, match="in time"):
            await SessionApi(client_with(attach=attach), 0.1).attach("s")

    async def should_return_how_far_the_api_has_stored(self):
        api = SessionApi(client_with(record=lambda session_id, payload: SimpleNamespace(stored_up_to=4)), 5)
        assert await api.record("s", []) == 4

    async def should_pass_the_reason_on_when_it_closes(self):
        seen = {}

        def close(*, session_id, payload):
            seen.update(session_id=session_id, reason=payload.reason)

        await SessionApi(client_with(close=close), 5).close("s", "idle")
        assert seen == {"session_id": "s", "reason": "idle"}


def attach_of(target: str = "10.0.0.1:22", **login) -> SshSessionAttach:
    values = {
        "credential_id": 1,
        "credential_name": "lab",
        "credential_type": "userpass",
        "username": "admin",
        "password": "pw",
    }
    values.update(login)
    return SshSessionAttach(
        session_id="s",
        actor="alice",
        node_id=1,
        hostname="r1",
        target=target,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        login=SshSessionLogin(**values),
    )


class TestTheDeviceOptions:
    def should_split_an_address_and_a_port(self):
        assert device.split_target("10.0.0.1:22") == ("10.0.0.1", 22)
        assert device.split_target("[2001:db8::1]:2222") == ("2001:db8::1", 2222)

    def should_log_in_with_a_password(self):
        options = device.options(attach_of(), ProxySettings(mode="local"))
        assert options["username"] == "admin"
        assert options["password"] == "pw"
        assert options["client_keys"] is None

    def should_log_in_with_a_key(self):
        key = asyncssh.generate_private_key("ssh-ed25519")
        pem = key.export_private_key().decode()
        options = device.options(
            attach_of(credential_type="ssh_key", password=None, private_key=pem), ProxySettings(mode="local")
        )
        assert options["password"] is None
        assert len(options["client_keys"]) == 1

    def should_log_in_with_a_key_that_has_a_passphrase(self):
        key = asyncssh.generate_private_key("ssh-ed25519")
        pem = key.export_private_key(passphrase="open sesame").decode()
        options = device.options(
            attach_of(credential_type="ssh_key", password=None, private_key=pem, passphrase="open sesame"),
            ProxySettings(mode="local"),
        )
        assert len(options["client_keys"]) == 1

    def should_not_look_for_keys_or_an_agent_on_this_computer(self):
        options = device.options(attach_of(), ProxySettings(mode="local"))
        assert options["client_keys"] is None
        assert options["agent_path"] is None

    def should_add_the_old_algorithms_only_when_asked(self):
        plain = device.options(attach_of(), ProxySettings(mode="local"))
        legacy = device.options(attach_of(), ProxySettings(mode="local", device_legacy_algorithms=True))
        assert "kex_algs" not in plain
        assert len(legacy["kex_algs"]) > 0 and len(legacy["encryption_algs"]) > 0

    async def should_say_so_when_the_device_cannot_be_reached(self):
        with pytest.raises(device.DeviceLoginRefused):
            await device.connect(attach_of("127.0.0.1:1"), ProxySettings(mode="local", device_timeout_seconds=2))

    async def should_say_so_when_the_key_is_not_a_key(self):
        with pytest.raises(device.DeviceLoginRefused):
            await device.connect(
                attach_of(credential_type="ssh_key", password=None, private_key="not a key"),
                ProxySettings(mode="local", device_timeout_seconds=2),
            )


BASE = "http://acex.test"
ATTACH = {
    "session_id": "sess-1",
    "actor": "alice",
    "node_id": 7,
    "hostname": "r1",
    "target": "10.0.0.1:22",
    "expires_at": "2027-01-01T12:00:00Z",
    "login": {
        "credential_id": 1,
        "credential_name": "lab",
        "credential_type": "userpass",
        "username": "admin",
        "password": "pw",
    },
}
INFO = {
    "session_id": "sess-1",
    "actor": "alice",
    "node_id": 7,
    "hostname": "r1",
    "agent_id": "a1",
    "target": "10.0.0.1:22",
    "mode": "proxy",
    "opened_at": "2027-01-01T11:00:00Z",
    "expires_at": "2027-01-01T12:00:00Z",
}


@pytest.fixture
def acex():
    from acex_client import Acex
    from acex_client.auth import NullAuthProvider

    with respx.mock(base_url=f"{BASE}/api/v1", assert_all_called=False) as router:
        router.head("/ai_ops/ai/ask/").mock(return_value=httpx.Response(404))
        router.route(method="HEAD").mock(return_value=httpx.Response(404))
        yield Acex(BASE, auth=NullAuthProvider()), router


class TestTheApiOverHttp:
    """The calls as the real client makes them, so that a change in the client's way of calling shows here."""

    async def should_take_a_session(self, acex):
        client, router = acex
        router.post("/operations/ssh_sessions/sess-1/attach").mock(return_value=httpx.Response(200, json=ATTACH))
        attach = await SessionApi(client, 5).attach("sess-1")
        assert attach.hostname == "r1"
        assert attach.login.password == "pw"

    async def should_say_it_is_used_when_the_api_says_conflict(self, acex):
        client, router = acex
        router.post("/operations/ssh_sessions/sess-1/attach").mock(return_value=httpx.Response(409, json={}))
        with pytest.raises(AttachRefused, match="already been used"):
            await SessionApi(client, 5).attach("sess-1")

    async def should_write_the_lines_with_their_moments_as_text(self, acex):
        client, router = acex
        route = router.post("/operations/ssh_sessions/sess-1/records").mock(
            return_value=httpx.Response(200, json={"stored_up_to": 2})
        )
        records = [
            SshSessionRecord(seq=1, at=datetime(2027, 1, 1, 11, 0, tzinfo=UTC), line="show version"),
            SshSessionRecord(seq=2, at=datetime(2027, 1, 1, 11, 1, tzinfo=UTC), line="exit"),
        ]
        assert await SessionApi(client, 5).record("sess-1", records) == 2
        sent = json.loads(route.calls.last.request.content)
        assert [r["line"] for r in sent["records"]] == ["show version", "exit"]
        assert sent["records"][0]["at"].startswith("2027-01-01T11:00:00")

    async def should_say_why_it_ends(self, acex):
        client, router = acex
        route = router.post("/operations/ssh_sessions/sess-1/close").mock(return_value=httpx.Response(200, json=INFO))
        await SessionApi(client, 5).close("sess-1", "idle")
        assert json.loads(route.calls.last.request.content) == {"reason": "idle"}

    async def should_call_a_server_error_unavailable(self, acex):
        client, router = acex
        router.post("/operations/ssh_sessions/sess-1/records").mock(return_value=httpx.Response(503, json={}))
        with pytest.raises(ApiUnavailable):
            await SessionApi(client, 5).record("sess-1", [])
