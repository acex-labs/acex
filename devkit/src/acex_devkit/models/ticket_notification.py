"""Which notification destinations hear of what happens to tickets, and from which priority up."""

from pydantic import BaseModel

from acex_devkit.tickets.models import TicketPriority


class TicketNotificationRule(BaseModel):
    destination_id: int
    #: A ticket is made.
    created: bool = True
    #: A comment is added.
    commented: bool = True
    #: The status changes.
    status: bool = True
    #: It is assigned to someone else.
    assigned: bool = True
    #: A report with the fingerprint of an open ticket comes again and is added to it as a comment.
    repeated: bool = False
    #: It also hears of internal comments: only for destinations of those who work the tickets.
    internal: bool = False
    #: The least priority a ticket needs to be told of.
    min_priority: TicketPriority = TicketPriority.low


class TicketNotificationRuleResponse(TicketNotificationRule):
    destination_name: str


__all__ = ["TicketNotificationRule", "TicketNotificationRuleResponse"]
