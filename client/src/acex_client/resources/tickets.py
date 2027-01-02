"""Tickets — `/tickets/*`: made and acted on through ACE-X, kept by the installation's ticket provider."""

from __future__ import annotations

from acex_devkit.models.ticket_notification import TicketNotificationRule, TicketNotificationRuleResponse
from acex_devkit.tickets import (
    Assignee,
    Ticket,
    TicketCommentCreate,
    TicketCreate,
    TicketEvent,
    TicketFinish,
    TicketPage,
    TicketProviderInfo,
    TicketReport,
    TicketUpdate,
)

from acex_client.resources.base import ActionMixin, Resource, action


class Tickets(Resource, ActionMixin):
    """Tickets — `/tickets`. ACE-X keeps no copy: each call goes to the ticket provider (ACE-X itself, Fuji, ...)."""

    path = "/tickets"

    @action("GET", "provider")
    def provider(self) -> TicketProviderInfo:
        """The installation's ticket provider and what it can do from ACE-X."""

    @action("GET", "")
    def query(self, view: str = "assigned", limit: int = 50, cursor: str | None = None) -> TicketPage:
        """A list as the caller's view: assigned, requested, open or all. Give next_cursor back for the next page."""

    @action("GET", "concerning")
    def concerning(self, kind: str, ref: str) -> list[Ticket]:
        """The tickets ACE-X knows to concern a node or a site."""

    @action("GET", "{id}")
    def get(self, id: str) -> Ticket: ...

    @action("POST", "")
    def create(self, payload: TicketCreate) -> Ticket:
        """Make a ticket; with the fingerprint of an open ticket, the report is added to that one instead."""

    @action("POST", "reports")
    def report(self, payload: TicketReport) -> Ticket:
        """Report a ticket as a machine (tickets.report), e.g. an alert source."""

    @action("PATCH", "{id}")
    def update(self, id: str, payload: TicketUpdate) -> Ticket:
        """Change the fields sent; an assignee sent as null unassigns."""

    @action("GET", "{id}/events")
    def events(self, id: str) -> list[TicketEvent]: ...

    @action("POST", "{id}/comments")
    def comment(self, id: str, payload: TicketCommentCreate) -> TicketEvent: ...

    @action("POST", "{id}/finish")
    def finish(self, id: str, payload: TicketFinish) -> Ticket:
        """As an AI agent: end its turn on a ticket assigned to it, with one comment, and the ticket waiting for an
        answer, resolved or handed over."""

    @action("GET", "assignees")
    def assignees(self, q: str = "") -> list[Assignee]: ...

    @action("GET", "notification_rules")
    def notification_rules(self) -> list[TicketNotificationRuleResponse]: ...

    @action("PUT", "notification_rules")
    def set_notification_rules(self, payload: list[TicketNotificationRule]) -> list[TicketNotificationRuleResponse]:
        """Replace the rules: a destination left out hears nothing of the tickets."""
