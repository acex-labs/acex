import asyncio
import json
import logging

import httpx
import pytest
from acex.bug_report import webhook
from acex.models.bug_report import BugReportCreate
from acex.settings import BugReportSettings, WebhookBugReportSettings

SCREENSHOT = "data:image/png;base64,iVBORw0KGgo="
ADDRESS = "https://receiver.example/hooks/abc123secret"


@pytest.fixture(autouse=True)
def no_target_from_the_environment(monkeypatch):
    for name in ("URL", "TOKEN"):
        monkeypatch.delenv(f"ACEX_BUG_REPORT_WEBHOOK_{name}", raising=False)


def report(**more) -> BugReportCreate:
    fields = {
        "title": "The node list is empty",
        "description": "Nodes shows no rows although the site has twelve.",
        "severity": "medium",
    }
    return BugReportCreate(**(fields | more))


class Receiver:
    def __init__(self, status: int = 202):
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status)

    @property
    def body(self) -> dict:
        [request] = self.requests
        return json.loads(request.content)


@pytest.fixture
def receiver(monkeypatch):
    def answering(status: int = 202) -> Receiver:
        host = Receiver(status)
        client = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(host), **kw))
        return host

    return answering


def target(**more) -> WebhookBugReportSettings:
    return WebhookBugReportSettings(url=ADDRESS, token="s3cret-token", **more)


def send(settings, payload=None, reporter=("user-1", "anna@example.com"), session_id="tab-7f3a"):
    return asyncio.run(webhook.dispatch(payload or report(), *reporter, settings, session_id))


def should_do_nothing_until_an_address_is_set(receiver):
    host = receiver()

    assert send(WebhookBugReportSettings()) is False
    assert host.requests == []


def should_post_the_report_as_json_with_the_token_as_a_bearer(receiver):
    host = receiver()

    assert send(target()) is True

    [request] = host.requests
    assert str(request.url) == ADDRESS
    assert request.method == "POST"
    assert request.headers["Authorization"] == "Bearer s3cret-token"
    assert request.headers["Content-Type"] == "application/json"
    assert host.body == {
        "reporter_id": "user-1",
        "reporter_email": "anna@example.com",
        "session_id": "tab-7f3a",
        "type": "bug",
        "title": "The node list is empty",
        "description": "Nodes shows no rows although the site has twelve.",
        "severity": "medium",
        "steps": None,
        "page_url": None,
        "screenshots": None,
    }


def should_send_no_authorization_when_there_is_no_token(receiver):
    host = receiver()

    send(WebhookBugReportSettings(url=ADDRESS))

    assert "Authorization" not in host.requests[0].headers


def should_send_a_feature_request_with_its_type_and_the_screenshots_as_the_form_sent_them(receiver):
    host = receiver()

    send(target(), report(type="feature_request", steps="1. Open Nodes", page_url="/nodes", screenshots=[SCREENSHOT]))

    assert host.body["type"] == "feature_request"
    assert host.body["steps"] == "1. Open Nodes"
    assert host.body["page_url"] == "/nodes"
    assert host.body["screenshots"] == [SCREENSHOT]


def should_leave_the_reporter_out_when_the_router_names_no_one(receiver):
    host = receiver()

    send(target(), reporter=(None, None))

    assert "reporter_id" not in host.body and "reporter_email" not in host.body
    assert host.body["session_id"] == "tab-7f3a"


@pytest.mark.parametrize("status", [200, 201, 202, 204])
def should_take_any_2xx_answer_as_taken(receiver, status):
    receiver(status)

    assert send(target()) is True


@pytest.mark.parametrize("status", [301, 302, 400, 401, 403, 404, 429, 500, 503])
def should_refuse_anything_but_2xx_without_naming_the_address_or_the_token(receiver, caplog, status):
    receiver(status)

    with caplog.at_level(logging.WARNING, logger="acex.bug_report.webhook"), pytest.raises(RuntimeError) as refused:
        send(target())

    assert str(refused.value) == f"the webhook answered {status}"
    assert str(status) in caplog.text
    for secret in ("receiver.example", "abc123secret", "s3cret-token"):
        assert secret not in caplog.text and secret not in str(refused.value)


def should_not_follow_a_redirect_with_the_token(receiver):
    host = receiver(302)

    with pytest.raises(RuntimeError):
        send(target())

    assert len(host.requests) == 1


def should_not_name_the_address_or_the_token_when_the_receiver_cannot_be_reached(monkeypatch):
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url} with {request.headers['Authorization']}")

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(unreachable), **kw))

    with pytest.raises(RuntimeError) as refused:
        send(target())

    assert str(refused.value) == "the webhook could not be reached (ConnectError)"
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def should_read_the_address_and_the_token_from_the_environment(monkeypatch):
    monkeypatch.setenv("ACEX_BUG_REPORT_WEBHOOK_URL", ADDRESS)
    monkeypatch.setenv("ACEX_BUG_REPORT_WEBHOOK_TOKEN", "s3cret-token")

    settings = BugReportSettings().webhook

    assert settings.configured
    assert settings.url.get_secret_value() == ADDRESS
    assert settings.token.get_secret_value() == "s3cret-token"
    assert "s3cret-token" not in repr(settings) and "abc123secret" not in repr(settings)


def should_be_off_without_settings():
    assert BugReportSettings().webhook.configured is False
