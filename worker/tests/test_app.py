"""Tests for building the worker's Celery app and running jobs through their handlers."""

from __future__ import annotations

import json
import ssl

import pytest
import respx
from acex_client import Acex
from acex_devkit.exceptions import AuthenticationFailed, ConnectionTimeout, PrivilegeFailed
from acex_devkit.models.job import JobResponse
from acex_devkit.models.worker import WorkerConnection
from acex_worker.app import create_app, execute
from acex_worker.handlers.base_handler import FailedWithResult, Handler
from httpx import Response
from pydantic import BaseModel

BASE = "http://test"
API = f"{BASE}/api/v1"

CONNECTION = WorkerConnection.model_validate(
    {
        "broker": {"host": "rabbitmq", "port": 5672, "vhost": "/", "user": "acex", "password": "p@ss/word"},
        "queues": [{"name": "acex.ztp", "durable": True}],
    }
)


class EchoData(BaseModel):
    text: str


class EchoResult(BaseModel):
    echoed: str


FAILURES = {
    "no-login": AuthenticationFailed("Authentication to 10.0.0.1 failed"),
    "no-config-mode": PrivilegeFailed("Login accepted, but configuration mode cannot be reached"),
    "no-route": ConnectionTimeout("Connection to 10.0.0.1 timed out"),
}


class Echo(Handler):
    def handle(self, client: Acex, job: JobResponse) -> EchoResult | None:
        data = EchoData.model_validate(job.data)
        if data.text == "boom":
            raise RuntimeError("it went boom")
        if data.text == "quiet":
            return None
        if data.text in FAILURES:
            raise FAILURES[data.text]
        if data.text == "partial":
            raise FailedWithResult(RuntimeError("it went boom"), EchoResult(echoed="half"), "Half of it was undone.")
        return EchoResult(echoed=data.text)


HANDLERS = {"acex.test.echo": Echo, "acex.test.other": Echo}


def job(job_id: int, state: str, data: dict | None = None) -> dict:
    return {
        "id": job_id,
        "type": "acex.test.echo",
        "data": data,
        "state": state,
        "created_by": "system",
        "created_at": "2026-10-09T00:00:00Z",
    }


@pytest.fixture
def client():
    with respx.mock:
        respx.get(f"{API}/auth/config").mock(return_value=Response(200, json={"enabled": False}))
        with Acex(BASE) as client:
            yield client


def test_app_connects_to_the_broker_it_was_handed(client):
    app = create_app(CONNECTION, client, HANDLERS)

    connection = app.connection_for_read()
    assert (connection.hostname, connection.port) == ("rabbitmq", 5672)
    assert (connection.userid, connection.password) == ("acex", "p@ss/word")
    assert connection.virtual_host == "/"


def test_app_declares_the_queues_as_handed_out(client):
    app = create_app(CONNECTION, client, HANDLERS)

    assert [(queue.name, queue.durable) for queue in app.conf.task_queues] == [("acex.ztp", True)]


TLS_CONNECTION = WorkerConnection.model_validate(
    {
        "broker": {
            "host": "tenant.amqp.example",
            "port": 443,
            "vhost": "/",
            "tls": True,
            "user": "acex",
            "password": "pw",
        },
        "queues": [{"name": "acex.ztp", "durable": True}],
    }
)


def test_app_connects_without_tls_unless_told_to(client):
    app = create_app(CONNECTION, client, HANDLERS)

    assert app.conf.broker_url.startswith("amqp://")
    assert not app.conf.broker_use_ssl


def test_app_connects_with_tls_to_the_host_it_was_handed(client, monkeypatch):
    for name in ("ACEX_BROKER_TLS_CA_FILE", "ACEX_BROKER_TLS_CERT_FILE", "ACEX_BROKER_TLS_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)

    app = create_app(TLS_CONNECTION, client, HANDLERS)

    assert app.conf.broker_url == "amqps://acex:pw@tenant.amqp.example:443/%2F"
    # Verify the broker, check its name and send it as SNI (None: kombu fills in the host of the URL).
    assert app.conf.broker_use_ssl == {"cert_reqs": ssl.CERT_REQUIRED, "server_hostname": None}


def test_app_presents_the_client_certificate_of_its_host(client, monkeypatch):
    monkeypatch.setenv("ACEX_BROKER_TLS_CA_FILE", "/tls/ca.crt")
    monkeypatch.setenv("ACEX_BROKER_TLS_CERT_FILE", "/tls/tls.crt")
    monkeypatch.setenv("ACEX_BROKER_TLS_KEY_FILE", "/tls/tls.key")

    app = create_app(TLS_CONNECTION, client, HANDLERS)

    assert app.conf.broker_use_ssl == {
        "cert_reqs": ssl.CERT_REQUIRED,
        "server_hostname": None,
        "ca_certs": "/tls/ca.crt",
        "certfile": "/tls/tls.crt",
        "keyfile": "/tls/tls.key",
    }


def test_the_tls_files_are_not_used_when_the_broker_does_not_use_tls(client, monkeypatch):
    monkeypatch.setenv("ACEX_BROKER_TLS_CERT_FILE", "/tls/tls.crt")
    monkeypatch.setenv("ACEX_BROKER_TLS_KEY_FILE", "/tls/tls.key")

    assert not create_app(CONNECTION, client, HANDLERS).conf.broker_use_ssl


def test_a_client_certificate_needs_its_key(client, monkeypatch):
    monkeypatch.delenv("ACEX_BROKER_TLS_KEY_FILE", raising=False)
    monkeypatch.setenv("ACEX_BROKER_TLS_CERT_FILE", "/tls/tls.crt")

    with pytest.raises(ValueError, match="both the certificate file and the key file"):
        create_app(TLS_CONNECTION, client, HANDLERS)


def test_app_has_a_task_per_job_type(client):
    app = create_app(CONNECTION, client, HANDLERS)

    assert {"acex.test.echo", "acex.test.other"} <= set(app.tasks)


def reports(route) -> list[dict]:
    return [json.loads(call.request.content) for call in route.calls]


def test_a_job_is_claimed_run_and_reported_with_its_result(client):
    route = respx.patch(f"{API}/workers/jobs/7").mock(
        side_effect=[
            Response(200, json=job(7, "running", {"text": "hi"})),
            Response(200, json=job(7, "succeeded", {"text": "hi"})),
        ]
    )

    execute(client, "acex.test.echo", Echo, 7)

    assert reports(route) == [
        {"state": "running"},
        {"state": "succeeded", "result": {"echoed": "hi"}},
    ]


def test_a_job_type_without_a_result_succeeds_without_one(client):
    route = respx.patch(f"{API}/workers/jobs/7").mock(
        side_effect=[
            Response(200, json=job(7, "running", {"text": "quiet"})),
            Response(200, json=job(7, "succeeded", {"text": "quiet"})),
        ]
    )

    execute(client, "acex.test.echo", Echo, 7)

    assert reports(route)[1] == {"state": "succeeded"}


def test_data_that_does_not_fit_the_job_type_fails_the_job(client):
    route = respx.patch(f"{API}/workers/jobs/7").mock(
        side_effect=[
            Response(200, json=job(7, "running", {"wrong": "field"})),
            Response(200, json=job(7, "failed")),
        ]
    )

    execute(client, "acex.test.echo", Echo, 7)

    assert reports(route)[1]["state"] == "failed"


def test_a_result_the_backend_rejects_fails_the_job(client):
    route = respx.patch(f"{API}/workers/jobs/7").mock(
        side_effect=[
            Response(200, json=job(7, "running", {"text": "hi"})),
            Response(422, json={"detail": "result does not fit"}),
            Response(200, json=job(7, "failed", {"text": "hi"})),
        ]
    )

    execute(client, "acex.test.echo", Echo, 7)

    last = reports(route)[2]
    assert last["state"] == "failed"
    assert last["error"].startswith("result rejected:")


def test_a_job_that_cannot_be_claimed_is_skipped(client):
    route = respx.patch(f"{API}/workers/jobs/7").mock(return_value=Response(409, json={"detail": "job 7 is succeeded"}))

    execute(client, "acex.test.echo", Echo, 7)

    assert len(route.calls) == 1


@pytest.mark.parametrize(
    ("text", "category"),
    [("no-login", "authentication_failed"), ("no-config-mode", "privilege_failed"), ("no-route", None), ("boom", None)],
)
def test_a_failure_of_the_credentials_is_reported_as_one(client, text, category):
    route = respx.patch(f"{API}/workers/jobs/7").mock(
        side_effect=[
            Response(200, json=job(7, "running", {"text": text})),
            Response(200, json=job(7, "failed", {"text": text})),
        ]
    )

    execute(client, "acex.test.echo", Echo, 7)

    last = reports(route)[1]
    assert last["state"] == "failed"
    assert last.get("error_category") == category


def test_a_failure_with_a_result_reports_both(client):
    route = respx.patch(f"{API}/workers/jobs/7").mock(
        side_effect=[
            Response(200, json=job(7, "running", {"text": "partial"})),
            Response(200, json=job(7, "failed", {"text": "partial"})),
        ]
    )

    execute(client, "acex.test.echo", Echo, 7)

    last = reports(route)[1]
    assert last["state"] == "failed"
    assert last["error"] == "it went boom\nHalf of it was undone."
    assert last["result"] == {"echoed": "half"}


def test_a_failure_whose_result_the_backend_refuses_is_reported_without_it(client):
    route = respx.patch(f"{API}/workers/jobs/7").mock(
        side_effect=[
            Response(200, json=job(7, "running", {"text": "partial"})),
            Response(422, json={"detail": "a result is only reported with state succeeded"}),
            Response(200, json=job(7, "failed", {"text": "partial"})),
        ]
    )

    execute(client, "acex.test.echo", Echo, 7)

    refused, retried = reports(route)[1:]
    assert refused["result"] == {"echoed": "half"}
    assert (retried["state"], retried["error"], retried.get("result")) == (
        "failed",
        "it went boom\nHalf of it was undone.",
        None,
    )
