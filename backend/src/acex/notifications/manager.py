"""Notification destinations, and the deliveries of messages to them.

A destination is somewhere ACE-X posts messages: a Teams or Slack channel through its webhook, or any HTTP endpoint.
Its URL carries the right to post, so it is kept in the credential store, in a `webhook` credential the destination
owns, as is a webhook's signing key.

A delivery is one message to one destination. The backend writes the message for the destination's kind when it is
sent and keeps it with the delivery; a worker posts it, from the queue `acex.notifications.webhooks`, and says what the
destination answered. A message that may go through later (the destination was down, busy or not reached) is tried
again, at most `len(RETRY_AFTER) + 1` times in all.
"""

import builtins
import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from acex.jobs.manager import JobPublishError
from acex.jobs.types import NOTIFICATION_WEBHOOK
from acex.models.authorship import dump_with_audit
from acex.models.notification import Moments, NotificationDelivery, NotificationDestination
from acex.notifications.messages import Messages
from acex.settings.sections import NotificationSettings
from acex_devkit.models.credential import CredentialCreate, CredentialUpdate
from acex_devkit.models.job import JobResponse, JobState
from acex_devkit.models.notification import (
    DeliveryResponse,
    DeliveryState,
    DestinationCreate,
    DestinationKind,
    DestinationResponse,
    DestinationUpdate,
    Notification,
    WebhookJob,
    WebhookRequest,
    WebhookResult,
)
from sqlmodel import col, select

logger = logging.getLogger(__name__)


class DestinationNotFound(LookupError):
    pass


class DestinationConflict(ValueError):
    """Another destination has the name."""


class DestinationInvalid(ValueError):
    """A source names destinations that do not exist."""


class DeliveryNotFound(LookupError):
    pass


class DeliveryConflict(ValueError):
    """The delivery is not waiting to be sent, or its destination is gone."""


class NotificationManager:
    CREDENTIAL_TYPE = "webhook"
    #: Seconds before each later try of a delivery that may go through then.
    RETRY_AFTER = (60, 300)
    #: Answers that may go another way later: too many requests, and the destination's own trouble.
    RETRY_STATUS = (408, 425, 429)
    #: Who sends a delivery no person started, such as a test's job.
    SYSTEM = "system"

    def __init__(self, db, credentials, jobs, settings: NotificationSettings):
        self.db = db
        self.credentials = credentials
        self.jobs = jobs
        self.settings = settings
        jobs.on_finished.append(self.finished)

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Destinations
    # ------------------------------------------------------------------

    def list(self) -> builtins.list[DestinationResponse]:
        with self.session() as session:
            rows = session.exec(select(NotificationDestination).order_by(NotificationDestination.name)).all()
            return [self.response(row) for row in rows]

    def get(self, id: int) -> DestinationResponse:
        with self.session() as session:
            return self.response(self.row(session, id))

    def create(self, payload: DestinationCreate) -> DestinationResponse:
        with self.session() as session:
            self.check_free(session, payload.name)
            credential = self.credentials.create(
                CredentialCreate(
                    name=self.credential_name(payload.name),
                    credential_type=self.CREDENTIAL_TYPE,
                    fields=self.fields(payload.url, payload.secret),
                )
            )
            row = NotificationDestination(
                **payload.model_dump(mode="json", include={"name", "kind", "description", "enabled"}),
                credential_id=credential.id,
                host=urlsplit(payload.url).hostname,
                signed=self.signs(payload.kind, payload.secret),
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.response(row)

    def update(self, id: int, payload: DestinationUpdate) -> DestinationResponse:
        sent = payload.model_dump(exclude_unset=True)
        with self.session() as session:
            row = self.row(session, id)
            if sent.get("name") not in (None, row.name):
                self.check_free(session, sent["name"], but=id)
            renamed = sent.get("name") not in (None, row.name)
            for key in ("name", "description", "enabled"):
                if sent.get(key) is not None:
                    setattr(row, key, sent[key])
            if renamed or "url" in sent or "secret" in sent:
                fields = self.credentials.get_secret(row.credential_id).fields if row.credential_id else {}
                url = sent.get("url") or fields.get("url", "")
                secret = sent["secret"] if "secret" in sent else fields.get("secret")
                self.credentials.update(
                    row.credential_id,
                    CredentialUpdate(name=self.credential_name(row.name), fields=self.fields(url, secret)),
                )
                row.host, row.signed = urlsplit(url).hostname, self.signs(row.kind, secret)
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.response(row)

    def delete(self, id: int) -> None:
        with self.session() as session:
            row = self.row(session, id)
            credential_id = row.credential_id
            for delivery in session.exec(select(NotificationDelivery).where(NotificationDelivery.destination_id == id)):
                delivery.destination_id = None
                session.add(delivery)
            session.delete(row)
            session.commit()
        if credential_id is not None:
            try:
                self.credentials.delete(credential_id)
            except Exception as exc:  # the destination is gone either way; a credential left behind is only clutter
                logger.warning(
                    f"[notifications] could not delete credential {credential_id} of destination {id}: {exc}"
                )

    def test(self, id: int, sent_by: str) -> DeliveryResponse:
        """Send the destination a message that says it is a test."""
        with self.session() as session:
            name = self.row(session, id).name
        notification = Notification(
            title="A test from ACE-X",
            severity="info",
            summary=f"This is a test of the destination **{name}**. When you can read it, ACE-X can post here.",
            link=self.settings.web_url,
        )
        [delivery] = self.send("test", None, notification, [id], sent_by, only_enabled=False)
        return delivery

    def check(self, ids: builtins.list[int]) -> None:
        """Refuse ids that name no destination."""
        if not ids:
            return
        with self.session() as session:
            query = select(NotificationDestination.id).where(col(NotificationDestination.id).in_(ids))
            found = set(session.exec(query))
        missing = sorted(set(ids) - found)
        if missing:
            raise DestinationInvalid(f"No notification destination with id {', '.join(map(str, missing))}.")

    # ------------------------------------------------------------------
    # Deliveries
    # ------------------------------------------------------------------

    def send(
        self,
        source_kind: str,
        source_id: int | None,
        notification: Notification,
        destination_ids: builtins.list[int],
        sent_by: str,
        only_enabled: bool = True,
    ) -> builtins.list[DeliveryResponse]:
        """Write the message for each destination and queue its delivery. Destinations that are gone, or disabled
        when `only_enabled`, get none."""
        if not destination_ids:
            return []
        with self.session() as session:
            query = select(NotificationDestination).where(col(NotificationDestination.id).in_(destination_ids))
            destinations = [d for d in session.exec(query).all() if d.enabled or not only_enabled]
            rows = [
                NotificationDelivery(
                    destination_id=d.id,
                    destination_name=d.name,
                    destination_kind=d.kind,
                    source_kind=source_kind,
                    source_id=source_id,
                    body=Messages.body(d.kind, notification, source_kind, source_id),
                )
                for d in destinations
            ]
            session.add_all(rows)
            session.commit()
            ids = [row.id for row in rows]
        for delivery_id in ids:
            self.enqueue(delivery_id, sent_by)
        return [self.delivery(delivery_id) for delivery_id in ids]

    def deliveries(
        self,
        source_kind: str | None = None,
        source_id: int | None = None,
        destination_id: int | None = None,
        limit: int = 50,
    ) -> builtins.list[DeliveryResponse]:
        """Deliveries, the latest first."""
        with self.session() as session:
            query = select(NotificationDelivery)
            if source_kind is not None:
                query = query.where(NotificationDelivery.source_kind == source_kind)
            if source_id is not None:
                query = query.where(NotificationDelivery.source_id == source_id)
            if destination_id is not None:
                query = query.where(NotificationDelivery.destination_id == destination_id)
            rows = session.exec(query.order_by(col(NotificationDelivery.id).desc()).limit(limit)).all()
            return [self.delivery_response(row) for row in rows]

    def delivery(self, id: int) -> DeliveryResponse:
        with self.session() as session:
            return self.delivery_response(self.delivery_row(session, id))

    def request(self, id: int) -> WebhookRequest:
        """What a worker posts for the delivery: the destination's URL, the message and its headers."""
        with self.session() as session:
            row = self.delivery_row(session, id)
            if row.state != DeliveryState.queued:
                raise DeliveryConflict(f"Delivery {id} is {row.state}, not waiting to be sent.")
            destination = session.get(NotificationDestination, row.destination_id) if row.destination_id else None
            if destination is None or destination.credential_id is None:
                raise DeliveryConflict(f"The destination of delivery {id} has been deleted.")
            body, kind, credential_id = row.body, destination.kind, destination.credential_id
        fields = self.credentials.get_secret(credential_id).fields
        headers = {"Content-Type": "application/json", "User-Agent": "ACE-X", "X-ACEX-Delivery": str(id)}
        if kind == DestinationKind.webhook and fields.get("secret"):
            headers["X-ACEX-Signature"] = Messages.signature(fields["secret"], body)
        return WebhookRequest(url=fields["url"], headers=headers, body=body)

    def finished(self, job: JobResponse) -> None:
        """Listens for finished jobs: a delivery's tells how it went, and whether it is tried again."""
        if job.type != NOTIFICATION_WEBHOOK.name:
            return
        ref = WebhookJob.model_validate(job.data)
        retry = False
        with self.session() as session:
            row = session.get(NotificationDelivery, ref.delivery_id)
            if row is None or row.state != DeliveryState.queued or row.job_id != job.id:
                return
            row.attempts += 1
            if job.state == JobState.succeeded:
                answer = WebhookResult.model_validate(job.result)
                row.status_code = answer.status_code
                if 200 <= answer.status_code < 300:
                    row.state, row.sent_at, row.error = DeliveryState.sent, datetime.now(UTC), None
                else:
                    row.error = f"The destination answered {answer.status_code}" + (
                        f": {answer.detail}" if answer.detail else "."
                    )
                    retry = self.may_go_through(answer.status_code)
            elif job.state == JobState.cancelled:
                row.error = "Its job was cancelled."
            else:
                row.error = job.error or "The destination could not be reached."
                retry = True
            if row.state == DeliveryState.queued:
                if retry and row.attempts <= len(self.RETRY_AFTER):
                    after = self.RETRY_AFTER[row.attempts - 1]
                else:
                    row.state, retry = DeliveryState.failed, False
            session.add(row)
            session.commit()
        if retry:
            self.enqueue(ref.delivery_id, job.created_by, datetime.now(UTC) + timedelta(seconds=after))

    def enqueue(self, delivery_id: int, sent_by: str, run_at: datetime | None = None) -> None:
        """Queue a try of the delivery. One that cannot be published fails the delivery."""
        try:
            job = self.jobs.enqueue(
                NOTIFICATION_WEBHOOK.name, WebhookJob(delivery_id=delivery_id), created_by=sent_by, run_at=run_at
            )
        except JobPublishError as exc:
            job, error = None, f"Its job could not be queued: {exc}"
        with self.session() as session:
            row = session.get(NotificationDelivery, delivery_id)
            if job is not None:
                row.job_id = job.id
            else:
                row.state, row.error = DeliveryState.failed, error
            session.add(row)
            session.commit()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @classmethod
    def may_go_through(cls, status_code: int) -> bool:
        return status_code in cls.RETRY_STATUS or status_code >= 500

    @staticmethod
    def fields(url: str, secret: str | None) -> dict[str, str]:
        return {"url": url, **({"secret": secret} if secret else {})}

    @staticmethod
    def signs(kind: str, secret: str | None) -> bool:
        return kind == DestinationKind.webhook and bool(secret)

    @staticmethod
    def credential_name(name: str) -> str:
        return f"notification-{name}"

    @staticmethod
    def check_free(session, name: str, but: int | None = None) -> None:
        other = session.exec(select(NotificationDestination).where(NotificationDestination.name == name)).first()
        if other is not None and other.id != but:
            raise DestinationConflict(f"A notification destination is already named {name!r}.")

    @staticmethod
    def row(session, id: int) -> NotificationDestination:
        row = session.get(NotificationDestination, id)
        if row is None:
            raise DestinationNotFound(f"No notification destination with id {id}.")
        return row

    @staticmethod
    def delivery_row(session, id: int) -> NotificationDelivery:
        row = session.get(NotificationDelivery, id)
        if row is None:
            raise DeliveryNotFound(f"No notification delivery with id {id}.")
        return row

    @staticmethod
    def response(row: NotificationDestination) -> DestinationResponse:
        return DestinationResponse.model_validate(dump_with_audit(row))

    @staticmethod
    def delivery_response(row: NotificationDelivery) -> DeliveryResponse:
        moments = {name: Moments.aware(getattr(row, name)) for name in ("created_at", "sent_at")}
        return DeliveryResponse.model_validate({**row.model_dump(exclude={"body"}), **moments})


__all__ = [
    "DeliveryConflict",
    "DeliveryNotFound",
    "DestinationConflict",
    "DestinationInvalid",
    "DestinationNotFound",
    "NotificationManager",
]
