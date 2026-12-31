"""Notification destinations, the messages sent to them, and the worker's side of sending one."""

import builtins

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.notifications import (
    DeliveryConflict,
    DeliveryNotFound,
    DestinationConflict,
    DestinationInvalid,
    DestinationNotFound,
)
from acex_devkit.models.notification import (
    DeliveryResponse,
    DestinationCreate,
    DestinationResponse,
    DestinationUpdate,
    WebhookRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Query, status

_READ = Depends(_auth.require_permission("notifications.read"))
_WRITE = Depends(_auth.require_permission("notifications.write"))
#: Hands out where a message goes, a URL that carries the right to post: for workers only.
_REPORT = Depends(_auth.require_permission("notifications.report"))


class NotificationRoutes:
    """The routes over destinations and deliveries, each answering the manager's refusals with their status."""

    STATUS = {
        DestinationNotFound: status.HTTP_404_NOT_FOUND,
        DeliveryNotFound: status.HTTP_404_NOT_FOUND,
        DestinationConflict: status.HTTP_409_CONFLICT,
        DeliveryConflict: status.HTTP_409_CONFLICT,
        DestinationInvalid: status.HTTP_422_UNPROCESSABLE_CONTENT,
    }

    def __init__(self, notifications):
        self.notifications = notifications

    def list(self) -> list[DestinationResponse]:
        """Every destination, by name. Their URLs are never returned: `host` tells them apart."""
        return self.notifications.list()

    def get(self, id: int) -> DestinationResponse:
        return self.answer(self.notifications.get, id)

    def create(self, payload: DestinationCreate) -> DestinationResponse:
        """Add a destination. Its URL, and a webhook's signing key, go into the credential store."""
        return self.answer(self.notifications.create, payload)

    def update(self, id: int, payload: DestinationUpdate) -> DestinationResponse:
        return self.answer(self.notifications.update, id, payload)

    def delete(self, id: int) -> None:
        """Delete a destination and its credential. What was sent to it stays, under its name."""
        self.answer(self.notifications.delete, id)

    def test(self, id: int, user: dict = Depends(_auth.get_current_user)) -> DeliveryResponse:  # noqa: B008
        """Send the destination a test message, even when it is disabled. Follow it in `/deliveries`."""
        return self.answer(self.notifications.test, id, _auth.actor_of(user))

    def deliveries(
        self,
        destination_id: int | None = None,
        source_kind: str | None = None,
        source_id: int | None = None,
        limit: int = Query(50, ge=1, le=500),
    ) -> builtins.list[DeliveryResponse]:
        """The messages sent, the latest first: to a destination, or about a source such as `ai_run` 12."""
        return self.notifications.deliveries(source_kind, source_id, destination_id, limit)

    def request(self, id: int) -> WebhookRequest:
        """What a worker posts for a delivery: the destination's URL, the message and its headers."""
        return self.answer(self.notifications.request, id)

    def answer(self, call, *args):
        try:
            return call(*args)
        except tuple(self.STATUS) as exc:
            raise HTTPException(status_code=self.STATUS[type(exc)], detail=str(exc)) from exc


def create_router(automation_engine):
    router = APIRouter(prefix=BASE_URL, tags=["Notifications"])
    routes = NotificationRoutes(automation_engine.notifications)
    base = "/notifications/destinations"
    router.add_api_route(
        base, routes.list, methods=["GET"], response_model=list[DestinationResponse], dependencies=[_READ]
    )
    router.add_api_route(
        base,
        routes.create,
        methods=["POST"],
        response_model=DestinationResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_WRITE],
    )
    router.add_api_route(
        f"{base}/{{id}}", routes.get, methods=["GET"], response_model=DestinationResponse, dependencies=[_READ]
    )
    router.add_api_route(
        f"{base}/{{id}}", routes.update, methods=["PATCH"], response_model=DestinationResponse, dependencies=[_WRITE]
    )
    router.add_api_route(
        f"{base}/{{id}}",
        routes.delete,
        methods=["DELETE"],
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[_WRITE],
    )
    router.add_api_route(
        f"{base}/{{id}}/test",
        routes.test,
        methods=["POST"],
        response_model=DeliveryResponse,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[_WRITE],
    )
    router.add_api_route(
        "/notifications/deliveries",
        routes.deliveries,
        methods=["GET"],
        response_model=list[DeliveryResponse],
        dependencies=[_READ],
    )
    router.add_api_route(
        "/workers/notifications/deliveries/{id}",
        routes.request,
        methods=["GET"],
        response_model=WebhookRequest,
        dependencies=[_REPORT],
    )
    return router
