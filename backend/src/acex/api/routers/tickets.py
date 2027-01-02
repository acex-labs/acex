"""Tickets, through the installation's ticket provider, and what the notification destinations hear of them."""

import builtins

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.notifications import DestinationInvalid
from acex_devkit.models.ticket_notification import TicketNotificationRule, TicketNotificationRuleResponse
from acex_devkit.tickets import (
    Assignee,
    Ticket,
    TicketCommentCreate,
    TicketCreate,
    TicketEvent,
    TicketFinish,
    TicketNotFound,
    TicketPage,
    TicketProviderInfo,
    TicketProviderUnavailable,
    TicketRefused,
    TicketReport,
    TicketUpdate,
    TicketView,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

_READ = Depends(_auth.require_permission("tickets.read"))
_WRITE = Depends(_auth.require_permission("tickets.write"))
_REPORT = Depends(_auth.require_permission("tickets.report"))
_RULES_READ = Depends(_auth.require_permission("notifications.read"))
_RULES_WRITE = Depends(_auth.require_permission("notifications.write"))
_USER = Depends(_auth.get_current_user)


class TicketRoutes:
    """The routes over the tickets, each answering the provider's refusals with their status."""

    STATUS = {
        TicketNotFound: status.HTTP_404_NOT_FOUND,
        TicketRefused: status.HTTP_422_UNPROCESSABLE_CONTENT,
        DestinationInvalid: status.HTTP_422_UNPROCESSABLE_CONTENT,
        ValueError: status.HTTP_422_UNPROCESSABLE_CONTENT,
        TicketProviderUnavailable: status.HTTP_502_BAD_GATEWAY,
        NotImplementedError: status.HTTP_501_NOT_IMPLEMENTED,
    }

    def __init__(self, tickets):
        self.tickets = tickets

    def provider(self) -> TicketProviderInfo:
        """The installation's ticket provider, and what it can do from ACE-X."""
        return self.tickets.info()

    def list(
        self,
        view: TicketView = TicketView.assigned,
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = None,
        user: dict = _USER,
    ) -> TicketPage:
        """One of the lists ACE-X shows, as the caller's view; give `next_cursor` back for the next page."""
        return self.answer(self.tickets.list, view, user, limit, cursor)

    def concerning(self, kind: str = Query(..., pattern="^(node|site)$"), ref: str = Query(...), user: dict = _USER):
        """The tickets ACE-X knows to concern a node or a site."""
        return self.answer(self.tickets.tickets_of, kind, ref, user)

    def create(self, payload: TicketCreate, response: Response, user: dict = _USER) -> Ticket:
        """Make a ticket as the caller (201). With a `fingerprint` of a ticket that is still open, the report is added
        to that ticket as a comment instead, and it is answered (200)."""
        return self.made(self.answer(self.tickets.create, payload, user), response)

    def report(self, payload: TicketReport, response: Response, user: dict = _USER) -> Ticket:
        """As making a ticket, for a machine reporting what it saw, such as an alert source: `source` says which."""
        return self.made(self.answer(self.tickets.report, payload, user), response)

    def assignees(self, q: str = "", user: dict = _USER) -> builtins.list[Assignee]:
        """Whom a ticket can be assigned to: the provider's people and groups, and the AI agents."""
        return self.answer(self.tickets.assignees, q, user)

    def get(self, id: str, user: dict = _USER) -> Ticket:
        return self.answer(self.tickets.get, id, user)

    def update(self, id: str, payload: TicketUpdate, user: dict = _USER) -> Ticket:
        """Change the fields sent; `assignee` sent as null unassigns."""
        return self.answer(self.tickets.update, id, payload, user)

    def events(self, id: str, user: dict = _USER) -> builtins.list[TicketEvent]:
        """The ticket's timeline, the oldest first."""
        return self.answer(self.tickets.events, id, user)

    def comment(self, id: str, payload: TicketCommentCreate, user: dict = _USER) -> TicketEvent:
        return self.answer(self.tickets.comment, id, payload, user)

    def finish(self, id: str, payload: TicketFinish, user: dict = _USER) -> Ticket:
        """An AI agent ends its turn on a ticket assigned to it: its one comment, and the ticket waiting for an
        answer, resolved or handed over."""
        return self.answer(self.tickets.finish, id, payload, user)

    def rules(self) -> builtins.list[TicketNotificationRuleResponse]:
        """Which destinations hear of what happens to tickets."""
        return self.tickets.notifier.rules()

    def set_rules(
        self, payload: builtins.list[TicketNotificationRule]
    ) -> builtins.list[TicketNotificationRuleResponse]:
        """Replace the rules: a destination left out hears nothing of the tickets."""
        return self.answer(self.tickets.notifier.set_rules, payload)

    @staticmethod
    def made(result: tuple[Ticket, bool], response: Response) -> Ticket:
        ticket, new = result
        response.status_code = status.HTTP_201_CREATED if new else status.HTTP_200_OK
        return ticket

    def answer(self, call, *args):
        try:
            return call(*args)
        except tuple(self.STATUS) as exc:
            code = next(code for kind, code in self.STATUS.items() if isinstance(exc, kind))
            raise HTTPException(status_code=code, detail=str(exc)) from exc


def create_router(automation_engine):
    if automation_engine.tickets is None:
        return None
    router = APIRouter(prefix=f"{BASE_URL}/tickets", tags=["Tickets"])
    routes = TicketRoutes(automation_engine.tickets)
    add = router.add_api_route
    add("/provider", routes.provider, methods=["GET"], response_model=TicketProviderInfo, dependencies=[_READ])
    add("", routes.list, methods=["GET"], response_model=TicketPage, dependencies=[_READ])
    add("", routes.create, methods=["POST"], response_model=Ticket, status_code=201, dependencies=[_WRITE])
    add("/reports", routes.report, methods=["POST"], response_model=Ticket, status_code=201, dependencies=[_REPORT])
    add("/concerning", routes.concerning, methods=["GET"], response_model=list[Ticket], dependencies=[_READ])
    add("/assignees", routes.assignees, methods=["GET"], response_model=list[Assignee], dependencies=[_READ])
    add(
        "/notification_rules",
        routes.rules,
        methods=["GET"],
        response_model=list[TicketNotificationRuleResponse],
        dependencies=[_RULES_READ],
    )
    add(
        "/notification_rules",
        routes.set_rules,
        methods=["PUT"],
        response_model=list[TicketNotificationRuleResponse],
        dependencies=[_RULES_WRITE],
    )
    add("/{id}", routes.get, methods=["GET"], response_model=Ticket, dependencies=[_READ])
    add("/{id}", routes.update, methods=["PATCH"], response_model=Ticket, dependencies=[_WRITE])
    add("/{id}/events", routes.events, methods=["GET"], response_model=list[TicketEvent], dependencies=[_READ])
    add(
        "/{id}/comments",
        routes.comment,
        methods=["POST"],
        response_model=TicketEvent,
        status_code=201,
        dependencies=[_WRITE],
    )
    add("/{id}/finish", routes.finish, methods=["POST"], response_model=Ticket, dependencies=[_WRITE])
    return router
