"""What the notification destinations hear of the tickets: a rule per destination says which happenings, from which
priority up, and whether internal comments too. The message links to the ticket in ACE-X."""

import builtins
import logging
from contextlib import contextmanager
from urllib.parse import quote

from acex.models.notification import NotificationDestination
from acex.models.ticket import TicketNotificationRuleRecord
from acex_devkit.models.notification import Notification, NotificationFact
from acex_devkit.models.ticket_notification import TicketNotificationRule, TicketNotificationRuleResponse
from acex_devkit.tickets import Actor, Ticket, TicketPriority, TicketStatus, TicketVisibility
from sqlmodel import col, select

logger = logging.getLogger("acex.tickets")


class TicketNotifier:
    #: The happenings a rule can say yes to, each a column of the rule.
    HAPPENINGS = ("created", "commented", "status", "assigned", "repeated")
    SEVERITY = {
        TicketPriority.low: "info",
        TicketPriority.normal: "info",
        TicketPriority.high: "warning",
        TicketPriority.critical: "critical",
    }
    #: The longest text of the ticket a message carries.
    MAX_TEXT = 1500

    def __init__(self, db, notifications, settings):
        """`notifications` is the NotificationManager, or None while there is none; `settings` its settings."""
        self.db = db
        self.notifications = notifications
        self.settings = settings

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    def rules(self) -> builtins.list[TicketNotificationRuleResponse]:
        with self.session() as session:
            query = select(TicketNotificationRuleRecord, NotificationDestination.name).join(
                NotificationDestination, NotificationDestination.id == TicketNotificationRuleRecord.destination_id
            )
            return [
                TicketNotificationRuleResponse(**row.model_dump(exclude={"id"}), destination_name=name)
                for row, name in session.exec(query.order_by(NotificationDestination.name))
            ]

    def set_rules(self, rules: builtins.list[TicketNotificationRule]) -> builtins.list[TicketNotificationRuleResponse]:
        """Make `rules` the rules: a destination left out hears nothing of the tickets."""
        ids = [rule.destination_id for rule in rules]
        if len(set(ids)) != len(ids):
            raise ValueError("A destination has more than one rule.")
        self.notifications.check(ids)
        with self.session() as session:
            for row in session.exec(select(TicketNotificationRuleRecord)).all():
                session.delete(row)
            session.flush()
            session.add_all(TicketNotificationRuleRecord(**rule.model_dump(mode="json")) for rule in rules)
            session.commit()
        return self.rules()

    def notify(self, happening: str, ticket: Ticket, link_id: int, actor: Actor, **about) -> None:
        """Tell the destinations whose rule wants it that `happening` befell `ticket`. `about` holds the comment's
        `text` and `visibility`, or the `old` and `new` of a change. Never fails what the ticket's change did."""
        if self.notifications is None:
            return
        visibility = about.get("visibility", TicketVisibility.public)
        try:
            with self.session() as session:
                rules = session.exec(
                    select(TicketNotificationRuleRecord).where(col(getattr(TicketNotificationRuleRecord, happening)))
                ).all()
            ids = [
                rule.destination_id
                for rule in rules
                if ticket.priority.rank >= TicketPriority(rule.min_priority).rank
                and (visibility != TicketVisibility.internal or rule.internal)
            ]
            if ids:
                self.notifications.send(
                    "ticket", link_id, self.message(happening, ticket, actor, about), ids, actor.name
                )
        except Exception as exc:
            logger.warning(f"[tickets] could not notify of ticket {ticket.id} ({happening}): {exc}")

    def message(self, happening: str, ticket: Ticket, actor: Actor, about: dict) -> Notification:
        facts = [
            NotificationFact(label="Status", value=ticket.status.value.replace("_", " ")),
            NotificationFact(label="Priority", value=ticket.priority.value),
            NotificationFact(
                label="Assignee", value=ticket.assignee.name or ticket.assignee.ref if ticket.assignee else "No one"
            ),
            NotificationFact(label="Requester", value=ticket.requester.name),
        ]
        if ticket.source:
            facts.append(NotificationFact(label="Source", value=ticket.source))
        if ticket.entities:
            facts.append(
                NotificationFact(label="Concerns", value=", ".join(f"{e.kind} {e.ref}" for e in ticket.entities))
            )
        severity = (
            "ok" if ticket.status in (TicketStatus.resolved, TicketStatus.closed) else self.SEVERITY[ticket.priority]
        )
        return Notification(
            title=f"#{ticket.id} {ticket.title}",
            severity=severity,
            summary=self.summary(happening, ticket, actor, about),
            facts=facts,
            link=f"{self.settings.web_url}/tickets/{quote(ticket.id, safe='')}"
            if self.settings.web_url
            else ticket.url,
            link_text="Open the ticket",
        )

    def summary(self, happening: str, ticket: Ticket, actor: Actor, about: dict) -> str:
        who = f"**{actor.name}**"
        if happening == "created":
            return f"{who} made the ticket.\n\n{self.cut(ticket.description)}".strip()
        if happening == "commented":
            internal = "an internal comment" if about.get("visibility") == TicketVisibility.internal else "a comment"
            return f"{who} added {internal}:\n\n{self.cut(about.get('text') or '')}"
        if happening == "status":
            return f"{who} set the status to **{about.get('new')}** (it was {about.get('old')})."
        if happening == "assigned":
            return f"{who} assigned it to **{about.get('new') or 'no one'}**."
        return f"It was reported again by {ticket.source or who}:\n\n{self.cut(about.get('text') or '')}"

    def cut(self, text: str) -> str:
        return text if len(text) <= self.MAX_TEXT else text[: self.MAX_TEXT - 1] + "…"


__all__ = ["TicketNotifier"]
