"""A person opens an SSH session to a node: a second login, made just now with their security key, proves who they are,
Vault signs their key as them for this one session with the address of the device inside, the agent of the node's site
is told, and they get what they need to connect."""

import base64
import json
import shutil
import struct
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from acex.api import auth
from acex.api.routers import ssh_sessions as ssh_sessions_router
from acex.audit import AuditLog
from acex.models import Site
from acex.settings.ssh_sessions import SshSessionSettings
from acex.ssh_sessions import SshSessionError, SshSessionManager, key_step
from acex.ssh_sessions import certificate as certificates
from acex.ssh_sessions.agent_queue import ask_agent
from acex.ssh_sessions.key_step import KeyStep
from acex.ssh_sessions.vault import VaultSigner
from acex_devkit.models.ssh_session import SshSessionRequest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwk, jwt
from kombu import Connection, Consumer, Producer, Queue
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

pytestmark = pytest.mark.anyio

ISSUER = "https://keycloak.example/realms/acex"
KEYCLOAK_CLAIMS = ("realm_access.roles", "resource_access.{audience}.roles")
KEY_ISSUER = "https://login.example/realms/keys"
KEY_CLIENT = "ssh-key-login"
VAULT = "https://vault.example:8200"
EXTENSION = "device-address"
PUBLIC_KEY = "sk-ssh-ed25519@openssh.com " + base64.b64encode(b"a key").decode() + " alice@laptop"
NOW = 1_800_000_000.0


@pytest.fixture
def anyio_backend():
    return "asyncio"


def configured(**changes) -> SshSessionSettings:
    values = {
        "broker": "broker.example:2222",
        "broker_host_key": "ssh-ed25519 AAAAbroker",
        "target_extension": EXTENSION,
        "vault_addr": VAULT,
        "vault_login_role": "acex-sessions",
        "vault_sign_role": "client",
        "key_issuer_url": KEY_ISSUER,
        "key_client_id": KEY_CLIENT,
        "rabbitmq": {"host": "mq.example"},
        **changes,
    }
    return SshSessionSettings(**values)


@pytest.fixture
def oidc():
    auth.configure(ISSUER, "acex")
    yield
    auth.configure(None)


def string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def make_certificate(
    principals=("abc",),
    extensions=None,
    critical=None,
    valid_before: float | None = None,
    kind="ssh-ed25519-cert-v01@openssh.com",
    user=True,
) -> str:
    """A certificate as OpenSSH writes it, with a signature that does not mean anything."""
    key_strings = {"ssh-ed25519-cert-v01@openssh.com": 1, "sk-ssh-ed25519-cert-v01@openssh.com": 2}[kind]

    def pairs(items: dict[str, str]) -> bytes:
        return string(b"".join(string(k.encode()) + string(string(v.encode()) if v else b"") for k, v in items.items()))

    blob = string(kind.encode()) + string(b"n" * 32)
    blob += b"".join(string(b"k" * 32) for _ in range(key_strings))
    blob += struct.pack(">QI", 1, 1 if user else 2) + string(b"key id")
    blob += string(b"".join(string(p.encode()) for p in principals))
    blob += struct.pack(">QQ", 0, int(valid_before or time.time() + 600))
    blob += pairs(critical or {}) + pairs(extensions if extensions is not None else {EXTENSION: "10.1.2.3:22"})
    blob += string(b"") + string(b"ca") + string(b"signature")
    return f"{kind} {base64.b64encode(blob).decode()}"


def key_login_provider():
    """The identity provider of the key login: a key to sign tokens with, and the document and keys it serves."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pem, {"keys": [{**jwk.construct(public.decode(), "RS256").to_dict(), "kid": "k1", "use": "sig"}]}


SIGNING_KEY, KEY_SET = key_login_provider()


def key_token(key=None, kid="k1", **changes) -> str:
    """The access token of a key login, as the client for it makes it, with what `changes` says otherwise."""
    now = time.time()
    claims = {
        "iss": KEY_ISSUER,
        "aud": KEY_CLIENT,
        "azp": KEY_CLIENT,
        "iat": now,
        "exp": now + 300,
        "auth_time": now - 20,
        "email": "Alice@Example.org",
        "email_verified": True,
        **changes,
    }
    claims = {name: value for name, value in claims.items() if value is not None}
    return jwt.encode(claims, key or SIGNING_KEY, algorithm="RS256", headers={"kid": kid})


class KeyLogin:
    """Answers the discovery document and the keys of the identity provider, and counts what it was asked."""

    def __init__(self, keys=None, down=False):
        self.keys = keys or KEY_SET
        self.down = down
        self.asked: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if self.down:
            raise httpx.ConnectError("no route")
        if request.url.path.endswith("/openid-configuration"):
            return httpx.Response(200, json={"jwks_uri": f"{KEY_ISSUER}/protocol/openid-connect/certs"})
        return httpx.Response(200, json=self.keys)


PERSON = {"preferred_username": "alice", "email": "alice@example.org"}


class TestTheKeyStep:
    def step(self, login=None, **changes):
        return KeyStep(configured(**changes), (login or KeyLogin()).transport())

    async def test_lets_a_recent_key_login_of_the_same_person_through(self):
        claims = await self.step().verify(key_token(), PERSON)
        assert claims["azp"] == KEY_CLIENT

    async def test_does_not_tell_one_spelling_of_an_email_from_another(self):
        await self.step().verify(key_token(email=" ALICE@example.ORG "), PERSON)

    async def test_asks_for_the_key_login_where_it_is_made_when_there_is_none(self):
        with pytest.raises(SshSessionError) as raised:
            await self.step().verify(None, PERSON)
        assert raised.value.status == 401
        challenge = raised.value.headers["WWW-Authenticate"]
        assert challenge.startswith("Bearer ")
        assert 'error="key_login_required"' in challenge
        assert f'key_issuer="{KEY_ISSUER}"' in challenge
        assert f'key_client_id="{KEY_CLIENT}"' in challenge
        assert 'max_age="300"' in challenge

    @pytest.mark.parametrize(
        ("token", "why"),
        [
            (lambda: key_token(auth_time=time.time() - 301), "too old"),
            (lambda: key_token(auth_time=None), "does not say when"),
            (lambda: key_token(auth_time=time.time() + 600), "in the future"),
            (lambda: key_token(azp="another-client"), "not made with the client"),
            (lambda: key_token(azp=None), "not made with the client"),
            (lambda: key_token(aud="another-client"), "not valid for this installation"),
            (lambda: key_token(iss="https://evil.example/realms/keys"), "not valid for this installation"),
            (lambda: key_token(exp=time.time() - 10), "has expired"),
            (lambda: key_token(key=key_login_provider()[0]), "not valid for this installation"),
            (lambda: "not a token", "not valid for this installation"),
        ],
    )
    async def test_asks_again_for_a_token_that_does_not_prove_a_login_just_made_with_the_key(self, token, why):
        with pytest.raises(SshSessionError) as raised:
            await self.step().verify(token(), PERSON)
        assert raised.value.status == 401
        assert why in str(raised.value)
        assert 'error="key_login_required"' in raised.value.headers["WWW-Authenticate"]

    @pytest.mark.parametrize(
        ("token", "text"),
        [
            (lambda: key_token(email="bob@example.org"), "another person"),
            (lambda: key_token(email=None), "no email"),
            (lambda: key_token(email_verified=False), "not verified"),
            (lambda: key_token(email_verified=None), "not verified"),
        ],
    )
    async def test_refuses_a_key_login_that_is_not_the_login_of_the_caller(self, token, text):
        with pytest.raises(SshSessionError, match=text) as raised:
            await self.step().verify(token(), PERSON)
        assert raised.value.status == 403

    async def test_refuses_a_caller_whose_token_has_no_email_to_compare_with(self):
        with pytest.raises(SshSessionError, match="another person") as raised:
            await self.step().verify(key_token(), {"preferred_username": "alice"})
        assert raised.value.status == 403

    async def test_can_do_without_a_verified_email_when_it_is_told_to(self):
        await self.step(key_require_verified_email=False).verify(key_token(email_verified=None), PERSON)

    async def test_waits_as_long_as_it_is_told_to(self):
        await self.step(key_max_age_seconds=600).verify(key_token(auth_time=time.time() - 400), PERSON)

    async def test_keeps_the_keys_of_the_provider_and_fetches_them_again_when_a_key_is_new(self):
        login = KeyLogin()
        step = self.step(login)
        await step.verify(key_token(), PERSON)
        await step.verify(key_token(), PERSON)
        assert len(login.asked) == 2  # the document and the keys, once

        other_pem, other_keys = key_login_provider()
        login.keys = {"keys": [{**other_keys["keys"][0], "kid": "k2"}]}
        step._keys_at -= 60  # the provider has changed its keys since
        await step.verify(key_token(key=other_pem, kid="k2"), PERSON)
        assert len(login.asked) == 4

    async def test_does_not_ask_the_provider_for_a_token_it_cannot_read(self):
        login = KeyLogin()
        step = self.step(login)
        for _ in range(3):
            with pytest.raises(SshSessionError):
                await step.verify("not a token", PERSON)
        assert login.asked == []

    async def test_does_not_fetch_the_keys_over_and_over_for_tokens_of_a_key_it_does_not_have(self):
        login = KeyLogin()
        step = self.step(login)
        other_pem, _ = key_login_provider()
        for _ in range(3):
            with pytest.raises(SshSessionError):
                await step.verify(key_token(key=other_pem, kid="a-key-nobody-has"), PERSON)
        assert len(login.asked) == 2

    async def test_says_when_the_provider_cannot_be_reached(self):
        with pytest.raises(SshSessionError, match="could not be reached") as raised:
            await self.step(KeyLogin(down=True)).verify(key_token(), PERSON)
        assert raised.value.status == 502


class TestTheCertificate:
    def test_reads_what_the_agent_reads(self):
        found = certificates.parse(make_certificate(("s1",), {EXTENSION: "10.1.2.3:22"}, valid_before=NOW))
        assert found.principals == ["s1"]
        assert found.extensions == {EXTENSION: b"10.1.2.3:22"}
        assert found.critical_options == {}
        assert found.user
        assert found.valid_before == datetime.fromtimestamp(NOW, UTC)

    @pytest.mark.parametrize("kind", ["ssh-ed25519-cert-v01@openssh.com", "sk-ssh-ed25519-cert-v01@openssh.com"])
    def test_reads_a_certificate_for_a_key_on_a_security_key_too(self, kind):
        found = certificates.check(make_certificate(("s1",), kind=kind), "s1", EXTENSION, "10.1.2.3:22")
        assert found.principals == ["s1"]

    @pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
    def test_reads_a_certificate_made_by_openssh(self, tmp_path):
        keygen = ["ssh-keygen", "-q", "-t", "ed25519", "-N", ""]
        subprocess.run([*keygen, "-f", str(tmp_path / "ca")], check=True)
        subprocess.run([*keygen, "-f", str(tmp_path / "user")], check=True)
        subprocess.run(
            ["ssh-keygen", "-q", "-s", str(tmp_path / "ca"), "-I", "id", "-n", "s1", "-V", "+10m"]
            + ["-O", f"extension:{EXTENSION}=10.1.2.3:22", str(tmp_path / "user.pub")],
            check=True,
        )
        line = (tmp_path / "user-cert.pub").read_text().strip()
        found = certificates.check(line, "s1", EXTENSION, "10.1.2.3:22")
        assert found.extensions[EXTENSION] == b"10.1.2.3:22"
        assert "permit-pty" in found.extensions

    @pytest.mark.parametrize(
        ("line", "problem"),
        [
            (make_certificate(("other",)), "principal"),
            (make_certificate(("s1", "s2")), "principal"),
            (make_certificate(("s1",), {EXTENSION: "10.9.9.9:22"}), "extension"),
            (make_certificate(("s1",), {}), "extension"),
            (make_certificate(("s1",), critical={"force-command": "ls"}), "critical"),
            (make_certificate(("s1",), user=False), "not a user certificate"),
            (make_certificate(("s1",), valid_before=time.time() - 5), "ended"),
        ],
    )
    def test_refuses_one_the_agent_would_refuse(self, line, problem):
        with pytest.raises(SshSessionError, match=problem) as raised:
            certificates.check(line, "s1", EXTENSION, "10.1.2.3:22")
        assert raised.value.status == 502

    @pytest.mark.parametrize("line", ["", "ssh-ed25519 AAAA", "ssh-ed25519-cert-v01@openssh.com !!!"])
    def test_refuses_what_it_cannot_read(self, line):
        with pytest.raises(SshSessionError, match="cannot read"):
            certificates.parse(line)


class Vault:
    """Answers Vault as it does, and keeps what it was asked."""

    def __init__(self, login=None, sign=None, revoke=None):
        self.login = login or (200, {"auth": {"client_token": "vault-token"}})
        self.sign = sign or (200, {"data": {"signed_key": "ssh-ed25519-cert-v01@openssh.com AAAA\n"}})
        self.revoke = revoke or (204, None)
        self.asked: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        path = request.url.path
        if path.endswith("/login"):
            status, body = self.login
        elif "/sign/" in path:
            status, body = self.sign
        else:
            status, body = self.revoke
        return httpx.Response(status, json=body) if body is not None else httpx.Response(status)

    def to(self, path_end: str) -> httpx.Request:
        return next(request for request in self.asked if request.url.path.endswith(path_end))


class TestSigningAsThePerson:
    async def test_logs_in_with_the_key_token_as_the_person_and_asks_for_a_certificate_for_one_session(self):
        services = Vault()
        signer = VaultSigner(configured(), services.transport())

        line = await signer.sign("key-token", PUBLIC_KEY, "s1", "10.1.2.3:22", 120)

        assert line == "ssh-ed25519-cert-v01@openssh.com AAAA"
        login = json.loads(services.to("/auth/jwt/login").content)
        assert login == {"role": "acex-sessions", "jwt": "key-token"}
        signing = services.to("/ssh/sign/client")
        assert signing.headers["X-Vault-Token"] == "vault-token"
        assert json.loads(signing.content) == {
            "public_key": PUBLIC_KEY,
            "valid_principals": "s1",
            "ttl": "120s",
            "extensions": {EXTENSION: "10.1.2.3:22"},
        }

    async def test_logs_in_where_it_is_told_to(self):
        services = Vault()
        signer = VaultSigner(configured(vault_login_mount="keys", vault_sign_mount="ssh-b"), services.transport())
        await signer.sign("key-token", PUBLIC_KEY, "s1", "10.1.2.3:22")
        assert services.to("/auth/keys/login")
        assert services.to("/ssh-b/sign/client")

    async def test_ends_the_login_in_vault_when_it_has_signed(self):
        services = Vault()
        await VaultSigner(configured(), services.transport()).sign("t", PUBLIC_KEY, "s1", "10.1.2.3:22")
        revoke = services.asked[-1]
        assert revoke.url.path == "/v1/auth/token/revoke-self"
        assert revoke.headers["X-Vault-Token"] == "vault-token"

    async def test_ends_the_login_in_vault_when_it_would_not_sign(self):
        services = Vault(sign=(400, {"errors": ["the key is not registered"]}))
        with pytest.raises(SshSessionError):
            await VaultSigner(configured(), services.transport()).sign("t", PUBLIC_KEY, "s1", "10.1.2.3:22")
        assert services.asked[-1].url.path == "/v1/auth/token/revoke-self"

    async def test_signs_when_the_login_could_not_be_ended(self):
        services = Vault(revoke=(500, {"errors": ["sealed"]}))
        assert await VaultSigner(configured(), services.transport()).sign("t", PUBLIC_KEY, "s1", "10.1.2.3:22")

    async def test_sends_the_namespace_when_vault_has_one(self):
        services = Vault()
        signer = VaultSigner(configured(vault_namespace="team"), services.transport())
        await signer.sign("t", PUBLIC_KEY, "s1", "10.1.2.3:22")
        assert services.to("/auth/jwt/login").headers["X-Vault-Namespace"] == "team"

    @pytest.mark.parametrize(
        ("changes", "status", "text"),
        [
            ({"login": (403, {"errors": ["permission denied"]})}, 403, "does not let you in: permission denied"),
            ({"login": (400, {"errors": ["role not found"]})}, 403, "role not found"),
            ({"login": (200, {"auth": {}})}, 502, "auth.client_token"),
            ({"sign": (400, {"errors": ["key is not registered", "second"]})}, 403, "not registered; second"),
            ({"sign": (503, {"errors": ["sealed"]})}, 502, "sealed"),
            (
                {"sign": (403, {"errors": ["1 error occurred:\n\t* permission denied\n\n"]})},
                403,
                "Vault does not sign your key: permission denied. Is your key registered for you in Vault?",
            ),
            (
                {"sign": (400, {"errors": ["2 errors occurred:\n\t* key not allowed\n\t* ttl too long\n\n"]})},
                403,
                "Vault does not sign your key: key not allowed; ttl too long",
            ),
            ({"sign": (200, {"data": {}})}, 502, "data.signed_key"),
        ],
    )
    async def test_says_which_of_the_steps_refused_and_why(self, changes, status, text):
        signer = VaultSigner(configured(), Vault(**changes).transport())
        with pytest.raises(SshSessionError) as raised:
            await signer.sign("t", PUBLIC_KEY, "s1", "10.1.2.3:22")
        assert raised.value.status == status
        assert text in str(raised.value)

    async def test_says_when_vault_cannot_be_reached(self):
        def unreachable(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route")

        signer = VaultSigner(configured(), httpx.MockTransport(unreachable))
        with pytest.raises(SshSessionError, match="Vault could not be reached") as raised:
            await signer.sign("t", PUBLIC_KEY, "s1", "10.1.2.3:22")
        assert raised.value.status == 502


MEMORY = SimpleNamespace(url="memory://", ssl_options=None)


class Agent:
    """An agent as the contract describes it: it makes its queue, takes the job and answers on `reply_to`."""

    def __init__(self, agent_id: str, answer: dict | None = None, content_type: str | None = "application/json"):
        self.queue = f"sessions.{agent_id}"
        self.answer = answer
        self.content_type = content_type
        self.jobs: list[tuple[dict, dict]] = []
        self.connection = Connection("memory://")
        self.channel = self.connection.channel()
        Queue(self.queue, durable=True)(self.channel).declare()
        self.done = threading.Event()
        self.stopped = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        def on_job(body, message):
            job = body if isinstance(body, dict) else json.loads(body)
            self.jobs.append((job, dict(message.properties)))
            message.ack()
            if self.answer is not None:
                reply = {"session_id": message.properties["correlation_id"], **self.answer}
                Producer(self.channel).publish(
                    json.dumps(reply),
                    exchange="",
                    routing_key=message.properties["reply_to"],
                    correlation_id=message.properties["correlation_id"],
                    content_type=self.content_type,
                    content_encoding="utf-8" if self.content_type else None,
                )
            self.done.set()

        with Consumer(
            self.channel, queues=[Queue(self.queue)], callbacks=[on_job], accept=["json", "application/data"]
        ):
            while not self.stopped:
                try:
                    self.connection.drain_events(timeout=0.2)
                except TimeoutError:
                    continue

    def stop(self):
        self.stopped = True
        self.thread.join(timeout=3)
        self.connection.close()


@pytest.fixture
def agent_factory():
    made: list[Agent] = []

    def make(*args, **kwargs):
        made.append(Agent(*args, **kwargs))
        return made[-1]

    yield make
    for agent in made:
        agent.stop()


class TestTheAgent:
    def test_gets_the_session_and_the_certificate_and_says_it_is_ready(self, agent_factory):
        agent = agent_factory("site-a", {"status": "ready", "agent_id": "site-a"})
        answer = ask_agent(MEMORY, "site-a", "abc123", "cert line", 5)
        assert answer["status"] == "ready"
        [(job, properties)] = agent.jobs
        assert job == {"session_id": "abc123", "certificate": "cert line"}
        assert properties["correlation_id"] == "abc123"
        assert properties["reply_to"]

    def test_takes_an_answer_that_has_no_content_type(self, agent_factory):
        agent_factory("site-a", {"status": "ready"}, content_type=None)
        assert ask_agent(MEMORY, "site-a", "abc123", "cert line", 5)["status"] == "ready"

    @pytest.mark.parametrize(
        ("reason", "status"),
        [
            ("busy", 503),
            ("untrusted", 502),
            ("lifetime", 502),
            ("target", 502),
            ("broker", 502),
            ("something-new", 502),
        ],
    )
    def test_says_why_the_agent_refused(self, agent_factory, reason, status):
        agent_factory("site-a", {"status": "refused", "reason": reason})
        with pytest.raises(SshSessionError) as raised:
            ask_agent(MEMORY, "site-a", "abc123", "cert line", 5)
        assert raised.value.status == status
        assert f"({reason})" in str(raised.value)

    def test_answers_on_a_queue_named_by_the_prefix_and_the_session(self, agent_factory):
        agent = agent_factory("site-a", {"status": "ready"})
        ask_agent(MEMORY, "site-a", "abc123", "cert line", 5)
        ask_agent(MEMORY, "site-a", "def456", "cert line", 5, reply_prefix="replies")
        assert [properties["reply_to"] for _, properties in agent.jobs] == ["acex.reply.abc123", "replies.def456"]

    @pytest.fixture
    def may_not_look(self, monkeypatch):
        """A login that may send to a queue but not declare it, not even to see that it is there."""
        from amqp.exceptions import AccessRefused
        from kombu.transport import memory

        declare = memory.Channel.queue_declare

        def queue_declare(self, queue=None, passive=False, **kwargs):
            if passive:
                raise AccessRefused("access to queue refused for this user", (50, 10), "Queue.declare")
            return declare(self, queue=queue, passive=passive, **kwargs)

        monkeypatch.setattr(memory.Channel, "queue_declare", queue_declare)

    def test_sends_the_job_without_looking_when_the_login_may_not_look_at_the_queue(self, agent_factory, may_not_look):
        agent = agent_factory("site-a", {"status": "ready", "agent_id": "site-a"})
        assert ask_agent(MEMORY, "site-a", "abc123", "cert line", 5)["status"] == "ready"
        assert [job["session_id"] for job, _ in agent.jobs] == ["abc123"]

    def test_says_what_to_allow_when_the_login_may_not_make_the_queue_of_the_answer(self, agent_factory, monkeypatch):
        from amqp.exceptions import AccessRefused
        from kombu.transport import memory

        declare = memory.Channel.queue_declare

        def queue_declare(self, queue=None, passive=False, **kwargs):
            if queue and queue.startswith("acex.reply."):
                raise AccessRefused("configure access refused", (50, 10), "Queue.declare")
            return declare(self, queue=queue, passive=passive, **kwargs)

        monkeypatch.setattr(memory.Channel, "queue_declare", queue_declare)
        agent_factory("site-a", {"status": "ready"})
        with pytest.raises(SshSessionError, match="ACEX_SSH_SESSIONS_REPLY_QUEUE_PREFIX") as raised:
            ask_agent(MEMORY, "site-a", "abc123", "cert line", 5)
        assert raised.value.status == 502
        assert "acex.reply.abc123" in str(raised.value)

    def test_gives_up_when_the_login_may_not_look_and_no_agent_listens(self, may_not_look):
        with pytest.raises(SshSessionError, match="did not answer within 1 s") as raised:
            ask_agent(MEMORY, "nowhere", "abc123", "cert line", 1)
        assert raised.value.status == 504

    def test_says_so_when_no_agent_ever_made_the_queue(self):
        with pytest.raises(SshSessionError, match="No agent has made the queue sessions.nobody") as raised:
            ask_agent(MEMORY, "nobody", "abc123", "cert line", 5)
        assert raised.value.status == 503

    def test_gives_up_when_the_agent_does_not_answer(self, agent_factory):
        agent_factory("site-a", None)
        started = time.monotonic()
        with pytest.raises(SshSessionError, match="did not answer within 2 s") as raised:
            ask_agent(MEMORY, "site-a", "abc123", "cert line", 2)
        assert raised.value.status == 504
        assert time.monotonic() - started < 6


def database(path=None):
    """An in-memory database shares one connection between all threads, so what two threads do at once is not isolated
    from each other. A test of what the database settles between concurrent calls gives it a file, where each thread
    has its own connection."""
    if path is None:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    else:
        engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    class Db:
        def __init__(self):
            self.engine = engine

        def get_session(self):
            with Session(engine) as session:
                yield session

    db = Db()
    with Session(engine) as session:
        session.add(Site(name="hq", ssh_session_agent="site-a"))
        session.add(Site(name="annex"))
        session.commit()
    return db


def node(site="hq", address="10.1.2.3", connection_type="ssh", hostname="sw1", primary=True):
    connection = SimpleNamespace(id=1, primary=primary, connection_type=connection_type, target_ip=address)
    return SimpleNamespace(
        id=7, logical_node=SimpleNamespace(hostname=hostname, site=site), management_connections=[connection]
    )


class Signer:
    """Signs as Vault does when asked right: one principal and the address, for the key it was given."""

    def __init__(self, line=None, error=None):
        self.line = line
        self.error = error
        self.asked: list[tuple] = []

    async def sign(self, key_token, public_key, principal, target, ttl_seconds=None):
        self.asked.append((key_token, public_key, principal, target))
        if self.error:
            raise self.error
        return self.line or make_certificate((principal,), {EXTENSION: target}, valid_before=time.time() + 600)


class Ask:
    def __init__(self, error=None):
        self.error = error
        self.asked: list[tuple] = []

    def __call__(self, broker, agent_id, session_id, certificate, timeout, reply_prefix="acex.reply"):
        self.asked.append((agent_id, session_id, certificate, timeout, reply_prefix))
        if self.error:
            raise self.error
        return {"status": "ready", "agent_id": agent_id}


class Nodes:
    def __init__(self, found):
        self.found = found

    async def get(self, id):
        if self.found is None:
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail=f"Node instance {id} not found")
        return self.found


class KeyStepCheck:
    """Says yes to the key token, or no with what the real check would say, and keeps what it was asked."""

    def __init__(self, error=None):
        self.error = error
        self.asked: list[tuple] = []

    async def verify(self, token, person):
        self.asked.append((token, person))
        if self.error:
            raise self.error
        return {}


FRESH = PERSON
REQUEST = SshSessionRequest(public_key=PUBLIC_KEY)


def manager(found=None, signer=None, ask=None, settings=None, db=None, key_check=None):
    db = db or database()
    return SshSessionManager(
        settings or configured(),
        db,
        AuditLog(db),
        Nodes(found if found is not None else node()),
        signer or Signer(),
        ask or Ask(),
        key_check or KeyStepCheck(),
    )


def audit_of(manager_):
    return [
        (e.actor, e.action, e.subject_type, e.subject_id, e.subject_label, e.summary)
        for e in AuditLog(manager_.db).query().items
    ]


class TestOpeningASession:
    async def test_gives_the_person_what_they_need_to_connect(self, oidc):
        signer, ask = Signer(), Ask()
        opened = await manager(signer=signer, ask=ask).open(7, REQUEST, FRESH, "person-token", "key-token")

        assert len(opened.session_id) == 32
        assert opened.agent_id == "site-a"
        assert opened.broker == "broker.example:2222"
        assert opened.broker_host_key == "ssh-ed25519 AAAAbroker"
        assert certificates.parse(opened.certificate).principals == [opened.session_id]
        assert 0 < (opened.expires_at - datetime.now(UTC)).total_seconds() <= 600

    async def test_signs_for_the_address_of_the_node_and_never_for_one_the_person_names(self, oidc):
        signer = Signer()
        await manager(node(address="10.8.0.9"), signer, Ask()).open(7, REQUEST, FRESH, "person-token", "key-token")
        [(token, key, principal, target)] = signer.asked
        assert (token, key, target) == ("key-token", PUBLIC_KEY, "10.8.0.9:22")
        assert len(principal) == 32

    async def test_hands_the_certificate_to_the_agent_of_the_site_with_the_wait(self, oidc):
        ask = Ask()
        opened = await manager(ask=ask, settings=configured(reply_timeout_seconds=45)).open(
            7, REQUEST, FRESH, "person-token", "key-token"
        )
        assert ask.asked == [("site-a", opened.session_id, opened.certificate, 45.0, "acex.reply")]

    async def test_names_the_queue_of_the_answer_as_it_is_told_to(self, oidc):
        ask = Ask()
        await manager(ask=ask, settings=configured(reply_queue_prefix="replies")).open(
            7, REQUEST, FRESH, "person-token", "key-token"
        )
        assert ask.asked[0][4] == "replies"

    async def test_makes_a_new_session_every_time(self, oidc):
        sessions = manager()
        first = await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        second = await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        assert first.session_id != second.session_id

    async def test_audits_who_opened_which_session_to_which_node_and_nothing_secret(self, oidc):
        sessions = manager()
        opened = await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        [(actor, action, subject_type, subject_id, label, summary)] = audit_of(sessions)
        assert (actor, action, subject_type, subject_id, label) == ("alice", "ssh_session.opened", "node", "7", "sw1")
        assert opened.session_id in summary
        assert "site-a" in summary
        assert PUBLIC_KEY not in summary
        assert opened.certificate not in summary
        assert "person-token" not in summary
        assert "key-token" not in summary

    @pytest.mark.parametrize(
        ("changes", "status", "text"),
        [
            (
                {"signer": Signer(error=SshSessionError(403, "Vault does not sign your key: not registered"))},
                403,
                "not registered",
            ),
            ({"ask": Ask(SshSessionError(504, "The agent site-a did not answer within 30 s"))}, 504, "did not answer"),
            ({"ask": Ask(SshSessionError(503, "The agent site-a refused the session (busy)"))}, 503, "busy"),
        ],
    )
    async def test_audits_a_session_that_failed_with_why(self, oidc, changes, status, text):
        sessions = manager(**changes)
        with pytest.raises(SshSessionError) as raised:
            await sessions.open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == status
        [(actor, action, _, _, label, summary)] = audit_of(sessions)
        assert (actor, action, label) == ("alice", "ssh_session.failed", "sw1")
        assert text in summary

    async def test_does_not_hand_the_agent_a_certificate_the_agent_would_refuse(self, oidc):
        ask = Ask()
        signer = Signer(line=make_certificate(("someone-else",)))
        with pytest.raises(SshSessionError, match="principal") as raised:
            await manager(signer=signer, ask=ask).open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == 502
        assert ask.asked == []

    @pytest.mark.parametrize(
        ("found", "status", "text"),
        [
            (node(address=None), 409, "no SSH management connection"),
            (node(connection_type="telnet"), 409, "no SSH management connection"),
            (node(address="sw1.example.net"), 409, "not an IP address"),
            (node(address="8.8.8.8"), 409, "not a private address"),
            (node(address="127.0.0.1"), 409, "not a private address"),
            (node(address="169.254.1.1"), 409, "not a private address"),
            (node(site=None), 409, "no site"),
            (node(site="annex"), 409, "names no agent"),
            (node(site="elsewhere"), 409, "names no agent"),
        ],
    )
    async def test_refuses_a_node_that_cannot_be_reached_through_an_agent_before_it_asks_vault(
        self, oidc, found, status, text
    ):
        signer = Signer()
        with pytest.raises(SshSessionError, match=text) as raised:
            await manager(found, signer).open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == status
        assert signer.asked == []

    async def test_takes_a_private_ipv6_address_too(self, oidc):
        signer = Signer()
        await manager(node(address="fd00::5"), signer).open(7, REQUEST, FRESH, "person-token", "key-token")
        assert signer.asked[0][3] == "fd00::5:22"

    async def test_prefers_the_primary_connection(self, oidc):
        found = node(address="10.0.0.1", primary=False)
        found.management_connections.append(
            SimpleNamespace(id=2, primary=True, connection_type="ssh", target_ip="10.0.0.2")
        )
        signer = Signer()
        await manager(found, signer).open(7, REQUEST, FRESH, "person-token", "key-token")
        assert signer.asked[0][3] == "10.0.0.2:22"

    async def test_checks_the_key_login_of_the_caller_before_anything_else(self, oidc):
        signer, ask = Signer(), Ask()
        check = KeyStepCheck(key_step.challenge(configured(), "the key login is too old"))
        with pytest.raises(SshSessionError) as raised:
            await manager(signer=signer, ask=ask, key_check=check).open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == 401
        assert 'error="key_login_required"' in raised.value.headers["WWW-Authenticate"]
        assert check.asked == [("key-token", FRESH)]
        assert signer.asked == [] and ask.asked == []

    async def test_does_not_audit_a_request_that_did_not_prove_the_key_step(self, oidc):
        sessions = manager(key_check=KeyStepCheck(key_step.challenge(configured(), "no")))
        with pytest.raises(SshSessionError):
            await sessions.open(7, REQUEST, FRESH, "person-token", None)
        assert audit_of(sessions) == []

    async def test_says_so_when_it_is_not_set_up(self, oidc):
        with pytest.raises(SshSessionError, match="ACEX_SSH_SESSIONS_VAULT_ADDR") as raised:
            await manager(settings=SshSessionSettings()).open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == 503

    async def test_needs_a_login_to_make_a_session_for_a_person(self):
        with pytest.raises(SshSessionError, match="no login") as raised:
            await manager().open(7, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status == 503

    async def test_needs_the_token_of_the_person(self, oidc):
        with pytest.raises(SshSessionError) as raised:
            await manager().open(7, REQUEST, FRESH, None, "key-token")
        assert raised.value.status == 401

    async def test_leaves_the_node_that_does_not_exist_to_the_inventory(self, oidc):
        from fastapi import HTTPException

        sessions = manager()
        sessions.node_instances = Nodes(None)
        with pytest.raises(HTTPException) as raised:
            await sessions.open(99, REQUEST, FRESH, "person-token", "key-token")
        assert raised.value.status_code == 404


class TestTheRoute:
    @pytest.fixture
    def client(self, oidc):
        sessions = manager()
        app = FastAPI()
        app.include_router(ssh_sessions_router.create_router(SimpleNamespace(ssh_sessions=sessions)))
        claims = dict(FRESH)
        app.dependency_overrides[auth.get_current_user] = lambda: claims
        app.dependency_overrides[auth.get_bearer_token] = lambda: "person-token"
        client = TestClient(app)
        client.claims = claims
        client.sessions = sessions
        return client

    def test_answers_201_with_the_session(self, client):
        response = client.post("/api/v1/inventory/node_instances/7/ssh_sessions", json={"public_key": PUBLIC_KEY})
        assert response.status_code == 201
        body = response.json()
        assert set(body) == {
            "session_id",
            "agent_id",
            "broker",
            "broker_host_key",
            "certificate",
            "expires_at",
            "mode",
            "proxy_host_key",
        }
        assert body["broker"] == "broker.example:2222"

    def test_hands_the_key_token_of_the_header_to_the_manager(self, client):
        url = "/api/v1/inventory/node_instances/7/ssh_sessions"
        client.post(url, json={"public_key": PUBLIC_KEY}, headers={"X-Acex-Key-Token": "from-the-header"})
        assert client.sessions.key_step.asked[-1][0] == "from-the-header"

    def test_answers_the_challenge_of_the_key_login_when_there_is_none(self, client):
        client.sessions.key_step.error = key_step.challenge(configured(), "the request holds no key login")
        response = client.post("/api/v1/inventory/node_instances/7/ssh_sessions", json={"public_key": PUBLIC_KEY})
        assert response.status_code == 401
        challenge = response.headers["WWW-Authenticate"]
        assert 'error="key_login_required"' in challenge
        assert KEY_ISSUER in challenge

    @pytest.mark.parametrize("key", ["", "not a key", "ssh-dss AAAA", "ssh-ed25519 !!!", PUBLIC_KEY + "\nsecond"])
    def test_refuses_what_is_not_one_public_key(self, client, key):
        response = client.post("/api/v1/inventory/node_instances/7/ssh_sessions", json={"public_key": key})
        assert response.status_code == 422

    def test_needs_the_permission(self, client):
        url = "/api/v1/inventory/node_instances/7/ssh_sessions"
        auth.configure_authorization("off", KEYCLOAK_CLAIMS, "enforce")
        try:
            refused = client.post(url, json={"public_key": PUBLIC_KEY})
            assert refused.status_code == 403
            assert "operations.session" in refused.json()["detail"]
            client.claims["realm_access"] = {"roles": ["operations.session"]}
            assert client.post(url, json={"public_key": PUBLIC_KEY}).status_code == 201
        finally:
            auth.configure_authorization("off", KEYCLOAK_CLAIMS)


class TestTheSiteNamesItsAgent:
    def test_takes_what_can_be_a_part_of_the_name_of_a_queue_and_nothing_else(self):
        from acex_devkit.models.site import SiteUpdate
        from pydantic import ValidationError

        assert SiteUpdate(ssh_session_agent="site-jump_1").ssh_session_agent == "site-jump_1"
        for bad in ("", "a b", "a.b", "-a", "a/b", "x" * 64):
            with pytest.raises(ValidationError):
                SiteUpdate(ssh_session_agent=bad)


class TestTheSettings:
    def test_are_off_until_everything_is_set_and_say_what_is_missing(self):
        assert not SshSessionSettings().configured
        assert "ACEX_SSH_SESSIONS_RABBITMQ_HOST" in SshSessionSettings().missing()
        assert configured().configured
        assert configured().missing() == []

    def test_read_the_key_login_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("ACEX_SSH_SESSIONS_KEY_ISSUER_URL", KEY_ISSUER)
        monkeypatch.setenv("ACEX_SSH_SESSIONS_KEY_CLIENT_ID", KEY_CLIENT)
        monkeypatch.setenv("ACEX_SSH_SESSIONS_KEY_ISSUER_VERIFY", "false")
        monkeypatch.setenv("ACEX_SSH_SESSIONS_KEY_REQUIRE_VERIFIED_EMAIL", "false")
        monkeypatch.setenv("ACEX_SSH_SESSIONS_RABBITMQ_HOST", "mq.example")
        settings = SshSessionSettings()
        assert (settings.key_issuer_url, settings.key_client_id) == (KEY_ISSUER, KEY_CLIENT)
        assert settings.key_issuer_verify is False
        assert settings.key_require_verified_email is False
        assert settings.key_max_age_seconds == 300
        assert settings.rabbitmq.url == "amqp://mq.example:5672/sessions"

    def test_name_the_queue_of_the_answers_from_the_environment(self, monkeypatch):
        assert SshSessionSettings().reply_queue_prefix == "acex.reply"
        monkeypatch.setenv("ACEX_SSH_SESSIONS_REPLY_QUEUE_PREFIX", "replies-a")
        assert SshSessionSettings().reply_queue_prefix == "replies-a"

    @pytest.mark.parametrize("prefix", ["", "amq.replies", "AMQ.x", "has space", "-start", "a" * 65])
    def test_do_not_take_a_prefix_rabbitmq_would_refuse_or_that_is_not_a_name(self, prefix):
        with pytest.raises(ValueError):
            SshSessionSettings(reply_queue_prefix=prefix)

    def test_say_that_the_key_login_is_missing_until_it_is_set(self):
        missing = configured(key_issuer_url=None, key_client_id=None).missing()
        assert missing == ["ACEX_SSH_SESSIONS_KEY_ISSUER_URL", "ACEX_SSH_SESSIONS_KEY_CLIENT_ID"]

    def test_do_not_let_a_session_outlast_what_an_hour_allows(self):
        with pytest.raises(ValueError):
            configured(certificate_ttl_seconds=7200)


def test_a_certificate_valid_until_a_moment_ago_is_not_taken():
    line = make_certificate(("s1",), valid_before=(datetime.now(UTC) - timedelta(seconds=1)).timestamp())
    with pytest.raises(SshSessionError, match="ended"):
        certificates.check(line, "s1", EXTENSION, "10.1.2.3:22")
