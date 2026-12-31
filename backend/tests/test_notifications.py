"""Notification destinations, and the deliveries of messages to them.

A destination's URL, and a webhook's signing key, are kept in the credential store and never returned. A message is
written for the destination's kind when it is sent, and a worker posts it from the queue of notifications; a delivery
that may go through later is tried again, and one the destination refuses is not.
"""

import hashlib
import hmac
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from acex.api import auth
from acex.api.routers import notifications as notifications_router
from acex.credentials.credential_manager import CredentialManager
from acex.jobs import JobManager
from acex.jobs.types import NOTIFICATION_WEBHOOK
from acex.messaging import queue_for
from acex.models.job import Job
from acex.models.notification import NotificationDelivery
from acex.notifications import (
    DeliveryConflict,
    DestinationConflict,
    DestinationInvalid,
    Messages,
    NotificationManager,
)
from acex.notifications.messages import MarkdownTables
from acex.settings.sections import NotificationSettings
from acex_devkit.models.job import JobState, JobUpdate
from acex_devkit.models.notification import (
    DestinationCreate,
    DestinationUpdate,
    Notification,
    NotificationFact,
    NotificationItem,
)
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

TEAMS_URL = "https://prod.westeurope.logic.azure.com/workflows/abc/triggers/manual/paths/invoke?sig=s3cret"


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _Producer:
    configured = True

    def __init__(self):
        self.published: list[tuple[str, int]] = []

    def publish(self, job_type: str, job_id: int) -> None:
        self.published.append((job_type, job_id))


class _Lab:
    def __init__(self):
        self.db = _Db()
        self.producer = _Producer()
        self.jobs = JobManager(self.db, self.producer)
        self.credentials = CredentialManager(self.db, Fernet.generate_key().decode())
        self.notifications = NotificationManager(
            self.db, self.credentials, self.jobs, NotificationSettings(web_url="https://acex.example")
        )

    def destination(self, **fields) -> int:
        body = {"name": "noc", "kind": "teams", "url": TEAMS_URL, **fields}
        return self.notifications.create(DestinationCreate(**body)).id

    def jobs_of(self, delivery_id: int) -> list[Job]:
        with Session(self.db.engine) as session:
            jobs = session.exec(select(Job).where(Job.type == NOTIFICATION_WEBHOOK.name).order_by(Job.id)).all()
            return [job for job in jobs if job.data["delivery_id"] == delivery_id]

    def answer(self, delivery_id: int, status_code: int | None = None, error: str | None = None, detail=None):
        """A worker sends the delivery's last queued try and says what the destination answered, or that it could
        not reach it."""
        [job] = [job for job in self.jobs_of(delivery_id) if job.state == "queued"]
        self.jobs.update(job.id, JobUpdate(state=JobState.running), worker="w")
        if error is not None:
            self.jobs.update(job.id, JobUpdate(state=JobState.failed, error=error), worker="w")
        else:
            result = {"status_code": status_code, "detail": detail}
            self.jobs.update(job.id, JobUpdate(state=JobState.succeeded, result=result), worker="w")

    def release(self, delivery_id: int) -> None:
        """Let the delivery's scheduled try become due, as the dispatcher does once its time has come."""
        with Session(self.db.engine) as session:
            for job in session.exec(select(Job).where(Job.state == JobState.scheduled)).all():
                if job.data["delivery_id"] == delivery_id:
                    job.state = JobState.queued
                    session.add(job)
            session.commit()


@pytest.fixture
def lab():
    return _Lab()


def report(items: int = 1) -> Notification:
    return Notification(
        title="noc: Warning · 1 finding",
        severity="warning",
        summary="**Two** uplinks are down. See [the runbook](https://wiki.example/uplinks).",
        facts=[NotificationFact(label="Task", value="Check the uplinks.")],
        items=[
            NotificationItem(
                title=f"Gi1/0/{n} down", severity="critical", nodes=["core-1"], detail="No light.", action="Check it."
            )
            for n in range(items)
        ],
        link="https://acex.example/autopilot/tasks/12",
    )


class TestMessages:
    def should_be_an_adaptive_card_for_teams(self):
        message = Messages.teams(report())
        [attachment] = message["attachments"]
        card = attachment["content"]
        assert (message["type"], attachment["contentType"]) == ("message", "application/vnd.microsoft.card.adaptive")
        assert card["body"][0] == {
            "type": "TextBlock",
            "text": "noc: Warning · 1 finding",
            "size": "Large",
            "weight": "Bolder",
            "wrap": True,
            "color": "warning",
        }
        assert card["body"][2] == {"type": "FactSet", "facts": [{"title": "Task", "value": "Check the uplinks."}]}
        assert card["body"][3]["items"][0]["color"] == "attention"
        assert card["actions"] == [{"type": "Action.OpenUrl", "title": "Open in ACE-X", "url": report().link}]

    def should_be_block_kit_for_slack_in_its_own_markdown(self):
        message = Messages.slack(report())
        assert message["text"] == ":large_orange_circle: noc: Warning · 1 finding"
        assert message["blocks"][0] == {
            "type": "header",
            "text": {"type": "plain_text", "text": "noc: Warning · 1 finding", "emoji": True},
        }
        summary = "*Two* uplinks are down. See <https://wiki.example/uplinks|the runbook>."
        assert message["blocks"][1]["text"]["text"] == summary
        assert message["blocks"][-1]["elements"][0]["url"] == report().link

    def should_list_at_most_ten_items_and_count_the_rest(self):
        card = Messages.teams(report(items=12))["attachments"][0]["content"]
        assert sum(block["type"] == "Container" for block in card["body"]) == 10
        assert card["body"][-1]["text"] == "… and 2 more."

    def should_be_the_notification_as_json_for_any_webhook(self):
        body = json.loads(Messages.body("webhook", report(), "ai_run", 12))
        assert body["source"] == {"kind": "ai_run", "id": 12}
        assert body["notification"]["items"][0]["nodes"] == ["core-1"]

    def should_be_signed_with_hmac_sha256(self):
        assert Messages.signature("key", "{}") == "sha256=" + hmac.new(b"key", b"{}", hashlib.sha256).hexdigest()


TABLE = """Two uplinks are hot.

| Status | Node and port | p95 | Last week |
|---|---|---|---|
| CRITICAL | syd-dc1-leaf-1 et-0/0/49 | 92,5 % | |
| WARNING | ams-dc1-leaf-1 et-0/0/48 | 71 % | 70 % |

Both are ongoing."""


class TestTables:
    """Slack's Markdown and Teams' text blocks have no tables, so a table in a report is drawn for each."""

    def should_split_the_text_around_each_table(self):
        [before, table, after] = MarkdownTables.split(TABLE)
        assert (before, after) == ("Two uplinks are hot.", "Both are ongoing.")
        assert table.header == ["Status", "Node and port", "p95", "Last week"]
        assert table.rows[0] == ["CRITICAL", "syd-dc1-leaf-1 et-0/0/49", "92,5 %", ""]

    def should_leave_text_with_pipes_but_no_rule_as_text(self):
        assert MarkdownTables.split("a | b\n| not | a table |") == ["a | b\n| not | a table |"]

    def should_be_an_adaptive_card_table_for_teams(self):
        card = Messages.teams(report().model_copy(update={"summary": TABLE}))["attachments"][0]["content"]
        assert card["version"] == "1.5"
        [before, table, after] = card["body"][1:4]
        assert before["text"] == "Two uplinks are hot." and after["text"] == "Both are ongoing."
        assert (table["type"], table["firstRowAsHeader"], len(table["columns"])) == ("Table", True, 4)
        header, first, _ = table["rows"]
        assert header["cells"][0]["items"][0] == {
            "type": "TextBlock",
            "text": "Status",
            "wrap": True,
            "weight": "Bolder",
        }
        assert [cell["items"][0]["text"] for cell in first["cells"]] == [
            "CRITICAL",
            "syd-dc1-leaf-1 et-0/0/49",
            "92,5 %",
            "",
        ]

    def should_be_a_line_per_row_for_slack_with_each_cell_named_by_its_column(self):
        text = Messages.slack(report().model_copy(update={"summary": TABLE}))["blocks"][1]["text"]["text"]
        assert text == (
            "Two uplinks are hot.\n\n"
            "• *CRITICAL* · Node and port: syd-dc1-leaf-1 et-0/0/49 · p95: 92,5 %\n"
            "• *WARNING* · Node and port: ams-dc1-leaf-1 et-0/0/48 · p95: 71 % · Last week: 70 %\n\n"
            "Both are ongoing."
        )

    def should_spread_a_long_summary_over_several_slack_sections_between_paragraphs(self):
        paragraph = "x" * 2000
        summary = "\n\n".join([paragraph] * 4)
        sections = Messages.slack(report().model_copy(update={"summary": summary}))["blocks"][1:5]
        assert [len(b["text"]["text"]) for b in sections] == [2000, 2000, 2000, 2000]


class TestADestination:
    def should_keep_its_url_in_the_credential_store_and_never_show_it(self, lab):
        destination = lab.notifications.get(lab.destination())
        assert "s3cret" not in destination.model_dump_json()
        assert (destination.host, destination.signed) == ("prod.westeurope.logic.azure.com", False)
        [credential] = lab.credentials.query()
        assert (credential.name, credential.credential_type) == ("notification-noc", "webhook")
        fields = lab.credentials.get_secret(credential.id).fields
        assert (fields["url"], fields.get("secret") or None) == (TEAMS_URL, None)

    def should_be_signed_when_a_webhook_has_a_secret(self, lab):
        id = lab.destination(kind="webhook", url="https://hooks.example/acex", secret="k")
        assert lab.notifications.get(id).signed

    def should_refuse_a_name_another_destination_has(self, lab):
        lab.destination()
        with pytest.raises(DestinationConflict):
            lab.destination(url="https://other.example")

    def should_replace_its_url_and_stop_signing_when_the_secret_is_cleared(self, lab):
        id = lab.destination(kind="webhook", url="https://hooks.example/acex", secret="k")
        changed = lab.notifications.update(id, DestinationUpdate(url="https://new.example/hook", secret=""))
        assert (changed.host, changed.signed) == ("new.example", False)

    def should_rename_its_credential_with_it(self, lab):
        lab.notifications.update(lab.destination(), DestinationUpdate(name="noc-night"))
        assert [c.name for c in lab.credentials.query()] == ["notification-noc-night"]

    def should_take_its_credential_with_it_and_leave_what_was_sent_to_it(self, lab):
        id = lab.destination()
        delivery = lab.notifications.test(id, "alice")
        lab.notifications.delete(id)
        assert lab.credentials.query() == []
        kept = lab.notifications.delivery(delivery.id)
        assert (kept.destination_id, kept.destination_name) == (None, "noc")


class TestADelivery:
    def should_be_queued_on_the_notifications_queue_with_only_its_id(self, lab):
        delivery = lab.notifications.test(lab.destination(), "alice")
        [job] = lab.jobs_of(delivery.id)
        assert (delivery.state, delivery.source_kind, job.data) == ("queued", "test", {"delivery_id": delivery.id})
        assert queue_for(job.type) == "acex.notifications.webhooks"
        assert lab.producer.published == [(NOTIFICATION_WEBHOOK.name, job.id)]

    def should_hand_the_worker_the_url_and_the_message(self, lab):
        delivery = lab.notifications.test(lab.destination(), "alice")
        request = lab.notifications.request(delivery.id)
        assert request.url == TEAMS_URL
        assert "X-ACEX-Signature" not in request.headers
        assert json.loads(request.body)["attachments"][0]["content"]["body"][0]["text"] == "A test from ACE-X"

    def should_sign_what_a_webhook_with_a_secret_is_sent(self, lab):
        id = lab.destination(kind="webhook", url="https://hooks.example/acex", secret="k")
        request = lab.notifications.request(lab.notifications.test(id, "alice").id)
        assert request.headers["X-ACEX-Signature"] == Messages.signature("k", request.body)

    def should_be_sent_when_the_destination_takes_it(self, lab):
        delivery = lab.notifications.test(lab.destination(), "alice")
        lab.answer(delivery.id, 202)
        sent = lab.notifications.delivery(delivery.id)
        assert (sent.state, sent.status_code, sent.attempts, sent.error) == ("sent", 202, 1, None)
        assert sent.sent_at is not None
        with pytest.raises(DeliveryConflict):
            lab.notifications.request(delivery.id)

    def should_be_tried_again_later_when_the_destination_is_down(self, lab):
        delivery = lab.notifications.test(lab.destination(), "alice")
        lab.answer(delivery.id, 503)
        again = lab.notifications.delivery(delivery.id)
        assert (again.state, again.attempts, again.error) == ("queued", 1, "The destination answered 503.")
        [_, retry] = lab.jobs_of(delivery.id)
        assert retry.state == "scheduled" and retry.run_at.replace(tzinfo=UTC) > datetime.now(UTC)

    def should_be_tried_again_when_the_destination_cannot_be_reached(self, lab):
        delivery = lab.notifications.test(lab.destination(), "alice")
        lab.answer(delivery.id, error="ConnectError: connection refused")
        assert lab.notifications.delivery(delivery.id).state == "queued"
        assert len(lab.jobs_of(delivery.id)) == 2

    def should_fail_after_its_last_try(self, lab):
        delivery = lab.notifications.test(lab.destination(), "alice")
        for _ in range(3):
            lab.answer(delivery.id, 500)
            lab.release(delivery.id)
        failed = lab.notifications.delivery(delivery.id)
        assert (failed.state, failed.attempts) == ("failed", 3)
        assert len(lab.jobs_of(delivery.id)) == 3

    def should_fail_at_once_when_the_destination_refuses_it(self, lab):
        delivery = lab.notifications.test(lab.destination(), "alice")
        lab.answer(delivery.id, 400, detail="Invalid card")
        failed = lab.notifications.delivery(delivery.id)
        assert (failed.state, failed.error) == ("failed", "The destination answered 400: Invalid card")
        assert len(lab.jobs_of(delivery.id)) == 1

    def should_not_go_to_a_disabled_destination_but_a_test_does(self, lab):
        id = lab.destination(enabled=False)
        assert lab.notifications.send("ai_run", 1, report(), [id], "alice") == []
        assert lab.notifications.test(id, "alice").state == "queued"

    def should_be_refused_for_a_destination_that_does_not_exist(self, lab):
        with pytest.raises(DestinationInvalid, match="id 99"):
            lab.notifications.check([lab.destination(), 99])

    def should_be_listed_by_source_the_latest_first(self, lab):
        id = lab.destination()
        first, second = (lab.notifications.send("ai_run", 7, report(), [id], "alice")[0] for _ in range(2))
        assert [d.id for d in lab.notifications.deliveries("ai_run", 7)] == [second.id, first.id]
        assert lab.notifications.deliveries("ai_run", 8) == []
        with Session(lab.db.engine) as session:
            assert session.get(NotificationDelivery, first.id).body.startswith('{"type": "message"')


class TestTheApi:
    @pytest.fixture
    def client(self, lab):
        app = FastAPI()
        app.include_router(notifications_router.create_router(SimpleNamespace(notifications=lab.notifications)))
        app.dependency_overrides[auth.get_current_user] = lambda: {"preferred_username": "alice"}
        return TestClient(app)

    def should_create_test_and_list_what_was_sent(self, client):
        body = {"name": "noc", "kind": "slack", "url": TEAMS_URL}
        created = client.post("/api/v1/notifications/destinations", json=body)
        assert created.status_code == 201 and "url" not in created.json()
        id = created.json()["id"]
        tested = client.post(f"/api/v1/notifications/destinations/{id}/test")
        assert tested.status_code == 202 and tested.json()["state"] == "queued"
        listed = client.get("/api/v1/notifications/deliveries", params={"destination_id": id}).json()
        assert [d["source_kind"] for d in listed] == ["test"]
        request = client.get(f"/api/v1/workers/notifications/deliveries/{tested.json()['id']}").json()
        assert request["url"] == TEAMS_URL

    def should_answer_a_refusal_with_its_status_and_reason(self, client):
        body = {"name": "noc", "kind": "slack", "url": TEAMS_URL}
        client.post("/api/v1/notifications/destinations", json=body)
        taken = client.post("/api/v1/notifications/destinations", json=body)
        assert taken.status_code == 409 and "already named 'noc'" in taken.json()["detail"]
        not_a_url = client.post("/api/v1/notifications/destinations", json={**body, "name": "x", "url": "hooks"})
        assert not_a_url.status_code == 422
        assert client.get("/api/v1/workers/notifications/deliveries/99").status_code == 404
