import asyncio
import json
import logging

import httpx
import pytest
from acex.bug_report import ado
from acex.models.bug_report import BugReportCreate
from acex.settings import AdoBugReportSettings

REPORT = BugReportCreate(
    title="The node list is empty",
    description="Nodes shows no rows although the site has twelve.",
    severity="medium",
)
AREA = r"Network Operations\Core Team"


@pytest.fixture(autouse=True)
def no_target_from_the_environment(monkeypatch):
    for name in ("SERVICE_PAT", "ORG", "PROJECT", "FEATURE_ID", "AREA_PATH"):
        monkeypatch.delenv(f"ACEX_BUG_REPORT_ADO_{name}", raising=False)


class Devops:
    """Azure DevOps as these tests need it: it keeps what it was sent and answers as it is told to."""

    def __init__(self, status: int = 200, **answer):
        self.status = status
        self.answer = answer or {"json": {"id": 4711}}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, **self.answer)

    @property
    def patch(self) -> list[dict]:
        [request] = self.requests
        return json.loads(request.content)


@pytest.fixture
def devops(monkeypatch):
    def answering(status: int = 200, **answer) -> Devops:
        host = Devops(status, **answer)
        client = httpx.AsyncClient
        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(host), **kwargs)
        )
        return host

    return answering


def target(**more) -> AdoBugReportSettings:
    return AdoBugReportSettings(
        service_pat="secret-pat", org="my-org", project="Network Operations", feature_id=123, **more
    )


def send(settings: AdoBugReportSettings) -> bool:
    return asyncio.run(ado.dispatch(REPORT, "user-1", "anna@example.com", settings))


def should_place_the_work_item_in_the_configured_area(devops):
    host = devops()

    assert send(target(area_path=AREA)) is True

    assert {"op": "add", "path": "/fields/System.AreaPath", "value": AREA} in host.patch


def should_leave_the_area_to_azure_devops_when_none_is_configured(devops):
    host = devops()

    assert send(target()) is True

    assert "/fields/System.AreaPath" not in [change["path"] for change in host.patch]


def should_read_the_area_from_the_environment_with_its_backslashes(monkeypatch):
    monkeypatch.setenv("ACEX_BUG_REPORT_ADO_AREA_PATH", AREA)

    assert AdoBugReportSettings().area_path == AREA


def should_send_a_project_name_with_spaces(devops):
    host = devops()

    send(target())

    [request] = host.requests
    assert request.url.raw_path == b"/my-org/Network%20Operations/_apis/wit/workitems/$User%20Story?api-version=7.1"


@pytest.mark.parametrize(
    ("status", "answer", "reason"),
    [
        (
            400,
            {"json": {"message": "TF401347: Invalid tree name given for work item -1, field 'System.AreaPath'."}},
            "TF401347: Invalid tree name given for work item -1, field 'System.AreaPath'.",
        ),
        (
            404,
            {"json": {"message": "TF200016: The following project does not exist: Network Operations."}},
            "TF200016: The following project does not exist: Network Operations.",
        ),
        (401, {}, "the token is not accepted (wrong, expired or revoked)"),
        (
            302,
            {"headers": {"location": "https://example.com/_signin"}, "html": "<html>Object moved</html>"},
            "the token is not accepted (wrong, expired or revoked)",
        ),
        (500, {"html": "<html>Service unavailable</html>"}, "no reason given"),
    ],
)
def should_log_why_azure_devops_refused_the_work_item(devops, caplog, status, answer, reason):
    devops(status, **answer)

    with caplog.at_level(logging.WARNING, logger="acex.bug_report.ado"), pytest.raises(httpx.HTTPStatusError):
        send(target())

    assert f"ADO refused the work item ({status}): {reason}" in caplog.text
    assert "secret-pat" not in caplog.text


def should_show_the_session_and_leave_out_the_reporter_when_there_is_none(devops):
    host = devops()

    assert asyncio.run(ado.dispatch(REPORT, None, None, target(), "tab-7f3a")) is True

    description = next(f["value"] for f in host.patch if f["path"] == "/fields/System.Description")
    assert "<b>Session:</b> tab-7f3a" in description
    assert "Reporter" not in description


def should_show_no_session_line_for_a_report_without_one(devops):
    host = devops()

    assert send(target()) is True

    description = next(f["value"] for f in host.patch if f["path"] == "/fields/System.Description")
    assert "Session" not in description and "<b>Reporter:</b> anna@example.com" in description


@pytest.mark.parametrize(
    ("kind", "title"),
    [("bug", "Bug: The node list is empty"), ("feature_request", "Feature request: The node list is empty")],
)
def should_title_the_work_item_by_what_the_report_is(devops, kind, title):
    host = devops()

    asyncio.run(ado.dispatch(REPORT.model_copy(update={"type": kind}), None, None, target()))

    assert {"op": "add", "path": "/fields/System.Title", "value": title} in host.patch
