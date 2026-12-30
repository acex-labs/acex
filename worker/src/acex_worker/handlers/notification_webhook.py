"""One delivery of a notification: post the message the backend wrote to the destination's webhook.

The backend writes the message for the destination's kind (Teams, Slack or any webhook) and decides from the answer
whether it went through, is tried again later or was refused; the worker only posts it and says what came back. The
URL carries the right to post, so it is never logged.
"""

import logging

import requests
from acex_client import Acex
from acex_devkit.models.job import JobResponse
from acex_devkit.models.notification import WebhookJob, WebhookResult

from acex_worker.handlers.base_handler import Handler

log = logging.getLogger("acex_worker")


class HandleNotificationWebhook(Handler):
    #: Seconds to connect and to wait for the answer.
    TIMEOUT = (5, 15)
    #: The most of an answer's body kept to say why it was refused.
    DETAIL = 300

    def handle(self, client: Acex, job: JobResponse) -> WebhookResult:
        ref = WebhookJob.model_validate(job.data)
        request = client.workers.notifications.request(delivery_id=ref.delivery_id)
        try:
            answer = requests.post(
                request.url, data=request.body.encode(), headers=request.headers, timeout=self.TIMEOUT
            )
        except requests.RequestException as exc:
            # The exception's text holds the URL, which is a secret: say only what kind of failure it was.
            raise RuntimeError(f"The destination could not be reached ({type(exc).__name__}).") from None
        log.info(f"Notification delivery {ref.delivery_id}: the destination answered {answer.status_code}")
        detail = None if answer.ok else (answer.text or "").strip()[: self.DETAIL] or None
        return WebhookResult(status_code=answer.status_code, detail=detail)
