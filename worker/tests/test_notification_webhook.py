"""A delivery of a notification: the worker posts what the backend wrote and says what the destination answered,
without ever showing the destination's URL, which carries the right to post."""

from types import SimpleNamespace

import pytest
import requests
from acex_devkit.models.notification import WebhookRequest
from acex_worker.handlers import notification_webhook
from acex_worker.handlers.notification_webhook import HandleNotificationWebhook
from acex_worker.registry import HANDLERS

URL = "https://hooks.slack.com/services/T0/B0/s3cret"
HEADERS = {"Content-Type": "application/json", "X-ACEX-Delivery": "4"}
REQUEST = WebhookRequest(url=URL, headers=HEADERS, body='{"text": "hi"}')


class FakeDeliveries:
    def __init__(self):
        self.asked: list[int] = []

    def request(self, delivery_id):
        self.asked.append(delivery_id)
        return REQUEST


class Post:
    """Stands in for requests.post: keeps what was posted and answers as told."""

    def __init__(self, status: int = 200, text: str = "", error: Exception | None = None):
        self.status, self.text, self.error = status, text, error
        self.posted: list[dict] = []

    def __call__(self, url, data, headers, timeout):
        self.posted.append({"url": url, "data": data, "headers": headers})
        if self.error is not None:
            raise self.error
        return SimpleNamespace(status_code=self.status, ok=200 <= self.status < 300, text=self.text)


def run(monkeypatch, post: Post):
    monkeypatch.setattr(notification_webhook.requests, "post", post)
    deliveries = FakeDeliveries()
    client = SimpleNamespace(workers=SimpleNamespace(notifications=deliveries))
    job = SimpleNamespace(id=9, type="acex.notifications.webhook", data={"delivery_id": 4})
    return HandleNotificationWebhook().handle_hook(client, job), deliveries


def test_it_is_the_handler_of_notification_webhooks():
    assert HANDLERS["acex.notifications.webhook"] is HandleNotificationWebhook


def test_it_posts_the_message_with_its_headers_and_says_what_came_back(monkeypatch):
    post = Post(status=202)
    response, deliveries = run(monkeypatch, post)
    assert deliveries.asked == [4]
    assert post.posted == [{"url": URL, "data": b'{"text": "hi"}', "headers": REQUEST.headers}]
    assert response.success and response.result == {"status_code": 202, "detail": None}


def test_a_refusal_is_a_result_with_why(monkeypatch):
    response, _ = run(monkeypatch, Post(status=400, text="invalid_blocks" + "x" * 400))
    assert response.success
    assert response.result["status_code"] == 400
    assert response.result["detail"].startswith("invalid_blocks") and len(response.result["detail"]) == 300


@pytest.mark.parametrize(
    "error", [requests.ConnectionError(f"Max retries exceeded with url: {URL}"), requests.Timeout(URL)]
)
def test_a_destination_out_of_reach_fails_the_job_without_showing_its_url(monkeypatch, error):
    response, _ = run(monkeypatch, Post(error=error))
    assert not response.success
    assert response.error == f"The destination could not be reached ({type(error).__name__})."
    assert "s3cret" not in response.error
