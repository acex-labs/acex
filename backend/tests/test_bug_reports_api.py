"""A bug report is accepted when at least one target took it. One that nothing took is lost, so the route says
that it failed instead of answering as if it had been sent."""

import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from acex.api import auth
from acex.api.routers import bug_reports
from acex.bug_report import ado, slack
from acex.settings import BugReportSettings, FileBugReportSettings, SlackBugReportSettings
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPORT = {
    "title": "The node list is empty",
    "description": "Nodes shows no rows although the site has twelve.",
    "severity": "medium",
}
URL = "/api/v1/bug-reports"


@pytest.fixture(autouse=True)
def no_targets_from_the_environment(monkeypatch):
    for name in (
        "FILE_DIR",
        "SLACK_WEBHOOK_URL",
        "WEBHOOK_URL",
        "WEBHOOK_TOKEN",
        "ADO_SERVICE_PAT",
        "ADO_ORG",
        "ADO_PROJECT",
        "ADO_FEATURE_ID",
    ):
        monkeypatch.delenv(f"ACEX_BUG_REPORT_{name}", raising=False)


def client_with(**targets) -> TestClient:
    app = FastAPI()
    app.include_router(
        bug_reports.create_router(SimpleNamespace(settings=SimpleNamespace(bug_report=BugReportSettings(**targets))))
    )
    app.dependency_overrides[auth.get_current_user] = lambda: {"sub": "user-1", "email": "anna@example.com"}
    return TestClient(app)


def folder(path) -> FileBugReportSettings:
    return FileBugReportSettings(dir=str(path))


def a_slack_that_fails(monkeypatch) -> SlackBugReportSettings:
    async def refuse(*_):
        raise ConnectionError("connection reset")

    monkeypatch.setattr(slack, "dispatch", refuse)
    return SlackBugReportSettings(webhook_url="https://hooks.example/T000/B000/secret")


def should_accept_a_report_that_the_folder_took(tmp_path):
    answer = client_with(file=folder(tmp_path)).post(URL, json=REPORT)

    assert answer.status_code == 202
    assert answer.json()["dispatched_to"] == ["file"]
    [written] = tmp_path.glob("*.json")
    saved = json.loads(written.read_text())
    assert saved["title"] == REPORT["title"]
    assert (saved["reporter_id"], saved["reporter_email"]) == ("user-1", "anna@example.com")


def should_refuse_a_report_when_no_target_is_configured(caplog):
    with caplog.at_level(logging.ERROR, logger="acex.api.bug_reports"):
        answer = client_with().post(URL, json=REPORT)

    assert answer.status_code == 503
    assert answer.json()["detail"] == "The bug report was not saved: bug reports are not set up on this installation."
    assert "no target is configured" in caplog.text


def should_refuse_a_report_when_the_only_target_fails(monkeypatch, caplog):
    with caplog.at_level(logging.ERROR, logger="acex.api.bug_reports"):
        answer = client_with(slack=a_slack_that_fails(monkeypatch)).post(URL, json=REPORT)

    assert answer.status_code == 502
    assert answer.json()["detail"] == "The bug report was not saved: sending it to Slack failed."
    assert "Slack failed" in caplog.text


def should_name_every_target_that_failed(monkeypatch, tmp_path):
    # A folder that cannot be made: its parent is a file.
    (tmp_path / "taken").write_text("")
    targets = {"slack": a_slack_that_fails(monkeypatch), "file": folder(tmp_path / "taken" / "reports")}

    answer = client_with(**targets).post(URL, json=REPORT)

    assert answer.status_code == 502
    assert answer.json()["detail"] == "The bug report was not saved: sending it to Slack and the folder failed."


def should_list_three_targets_that_failed_as_they_are_read_out(monkeypatch, tmp_path):
    async def refuse(*_):
        raise ConnectionError("connection reset")

    monkeypatch.setattr(ado, "dispatch", refuse)
    (tmp_path / "taken").write_text("")
    targets = {"slack": a_slack_that_fails(monkeypatch), "file": folder(tmp_path / "taken" / "reports")}

    answer = client_with(**targets).post(URL, json=REPORT)

    assert (
        answer.json()["detail"]
        == "The bug report was not saved: sending it to Slack, Azure DevOps and the folder failed."
    )


def should_accept_a_report_that_one_target_took_although_another_failed(monkeypatch, tmp_path):
    answer = client_with(slack=a_slack_that_fails(monkeypatch), file=folder(tmp_path)).post(URL, json=REPORT)

    assert answer.status_code == 202
    assert answer.json()["dispatched_to"] == ["file"]
    assert len(list(tmp_path.glob("*.json"))) == 1


def should_not_show_the_webhook_address_in_the_refusal(monkeypatch):
    answer = client_with(slack=a_slack_that_fails(monkeypatch)).post(URL, json=REPORT)

    assert "hooks.example" not in answer.text
    assert "secret" not in answer.text


def should_refuse_a_report_from_a_token_without_a_subject(tmp_path):
    client = client_with(file=folder(tmp_path))
    client.app.dependency_overrides[auth.get_current_user] = lambda: {"email": "anna@example.com"}

    assert client.post(URL, json=REPORT).status_code == 401
    assert list(tmp_path.glob("*.json")) == []


def should_carry_the_session_it_was_sent_from_and_drop_one_that_is_not_an_id(tmp_path):
    client = client_with(file=folder(tmp_path))

    assert client.post(URL, json=REPORT, headers={"X-ACEX-Session": "tab-7f3a"}).status_code == 202
    assert client.post(URL, json=REPORT, headers={"X-ACEX-Session": "not an id; <b>"}).status_code == 202
    assert client.post(URL, json=REPORT).status_code == 202

    saved = [json.loads(path.read_text())["session_id"] for path in sorted(tmp_path.glob("*.json"))]
    assert sorted(saved, key=str) == [None, None, "tab-7f3a"]


def should_leave_out_the_reporter_and_keep_the_session_when_asked_to(tmp_path):
    answer = client_with(file=folder(tmp_path), include_reporter=False).post(
        URL, json=REPORT, headers={"X-ACEX-Session": "tab-7f3a"}
    )

    assert answer.status_code == 202
    assert answer.json()["reporter_id"] is None and answer.json()["reporter_email"] is None
    [written] = tmp_path.glob("*.json")
    saved = json.loads(written.read_text())
    assert "reporter_id" not in saved and "reporter_email" not in saved
    assert "user-1" not in written.read_text() and "anna@example.com" not in written.read_text()
    assert saved["session_id"] == "tab-7f3a"


def should_name_the_reporter_by_default():
    assert BugReportSettings().include_reporter is True


def should_show_the_session_in_slack_and_leave_out_the_reporter_when_asked_to():
    from acex.models.bug_report import BugReportCreate

    report = BugReportCreate(**REPORT)
    named = json.dumps(slack._build_blocks(report, "anna@example.com", "tab-7f3a"))
    anonymous = json.dumps(slack._build_blocks(report, None, "tab-7f3a"))

    assert "tab-7f3a" in named and "anna@example.com" in named
    assert "tab-7f3a" in anonymous and "Reporter" not in anonymous
    assert "Session" not in json.dumps(slack._build_blocks(report, "anna@example.com"))


SCREENSHOT = "data:image/png;base64,iVBORw0KGgo="


def a_slack_that_takes_it(monkeypatch) -> SlackBugReportSettings:
    async def take(*_):
        return True

    monkeypatch.setattr(slack, "dispatch", take)
    return SlackBugReportSettings(webhook_url="https://hooks.example/T000/B000/secret")


def should_say_that_the_screenshots_were_lost_when_only_slack_took_the_report(monkeypatch):
    answer = client_with(slack=a_slack_that_takes_it(monkeypatch)).post(
        URL, json=REPORT | {"screenshots": [SCREENSHOT]}
    )

    assert answer.status_code == 202
    assert answer.json()["dispatched_to"] == ["slack"]
    assert answer.json()["screenshots_kept"] is False


def should_say_that_the_screenshots_were_kept_when_the_folder_took_them(monkeypatch, tmp_path):
    answer = client_with(slack=a_slack_that_takes_it(monkeypatch), file=folder(tmp_path)).post(
        URL, json=REPORT | {"screenshots": [SCREENSHOT]}
    )

    assert answer.json()["dispatched_to"] == ["slack", "file"]
    assert answer.json()["screenshots_kept"] is True
    assert len(list(tmp_path.glob("*.png"))) == 1


def should_not_say_anything_about_screenshots_when_the_report_has_none(tmp_path):
    answer = client_with(file=folder(tmp_path)).post(URL, json=REPORT)

    assert answer.json()["screenshots_kept"] is None


def a_webhook(monkeypatch, status: int = 202):
    from acex.settings import WebhookBugReportSettings

    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(status)

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(answer), **kw))
    return WebhookBugReportSettings(url="https://receiver.example/hooks/abc123", token="s3cret"), seen


def should_hand_a_report_to_the_webhook_and_to_slack_too(monkeypatch):
    webhook_settings, seen = a_webhook(monkeypatch)

    answer = client_with(slack=a_slack_that_takes_it(monkeypatch), webhook=webhook_settings).post(
        URL, json=REPORT | {"type": "feature_request", "screenshots": [SCREENSHOT]}
    )

    assert answer.status_code == 202
    assert answer.json()["dispatched_to"] == ["slack", "webhook"]
    assert answer.json()["type"] == "feature_request"
    assert answer.json()["screenshots_kept"] is True
    [request] = seen
    sent = json.loads(request.content)
    assert (sent["type"], sent["reporter_email"], sent["screenshots"]) == (
        "feature_request",
        "anna@example.com",
        [SCREENSHOT],
    )


def should_leave_the_reporter_out_of_what_the_webhook_gets_when_asked_to(monkeypatch):
    webhook_settings, seen = a_webhook(monkeypatch)

    answer = client_with(webhook=webhook_settings, include_reporter=False).post(URL, json=REPORT)

    assert answer.status_code == 202
    sent = json.loads(seen[0].content)
    assert "reporter_id" not in sent and "reporter_email" not in sent
    assert "user-1" not in seen[0].content.decode() and "anna@example.com" not in seen[0].content.decode()


def should_accept_a_report_that_slack_took_although_the_webhook_refused_it(monkeypatch, caplog):
    webhook_settings, _ = a_webhook(monkeypatch, status=403)

    with caplog.at_level(logging.WARNING):
        answer = client_with(slack=a_slack_that_takes_it(monkeypatch), webhook=webhook_settings).post(URL, json=REPORT)

    assert answer.status_code == 202
    assert answer.json()["dispatched_to"] == ["slack"]
    assert "the webhook answered 403" in caplog.text
    for secret in ("receiver.example", "abc123", "s3cret"):
        assert secret not in caplog.text


def should_refuse_a_report_when_the_only_target_is_a_webhook_that_refuses_it(monkeypatch):
    webhook_settings, _ = a_webhook(monkeypatch, status=500)

    answer = client_with(webhook=webhook_settings).post(URL, json=REPORT)

    assert answer.status_code == 502
    assert answer.json()["detail"] == "The bug report was not saved: sending it to the webhook failed."
    assert "receiver.example" not in answer.text


def should_take_a_report_as_a_bug_when_it_does_not_say_what_it_is(tmp_path):
    client_with(file=folder(tmp_path)).post(URL, json=REPORT)

    [written] = tmp_path.glob("*.json")
    assert json.loads(written.read_text())["type"] == "bug"


def should_refuse_a_report_of_a_kind_that_is_not_known():
    assert client_with().post(URL, json=REPORT | {"type": "praise"}).status_code == 422
