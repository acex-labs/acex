"""The interface of a ticket provider: the system that keeps the tickets of an installation, behind one adapter.

An installation has one provider at a time (ACEX_TICKETS_PROVIDER). ACE-X keeps no copy of the tickets: it asks the
provider each time, as the caller, and keeps beside them only what is its own (the nodes and sites a ticket concerns,
the fingerprint of what made it). An adapter in a package of its own registers under the entry point group
`acex.ticket_providers`, named by its `name`:

    [project.entry-points."acex.ticket_providers"]
    acme = "acme_tickets:AcmeTicketProvider"

Its settings come from the environment as ACEX_TICKETS_<NAME>_<FIELD>, one variable per field of `settings_model`:
a provider that logs in as a system account keeps that account's token there, not in the database.
"""

from abc import ABC, abstractmethod
from typing import ClassVar

from pydantic import BaseModel

from acex_devkit.tickets.models import (
    Actor,
    Assignee,
    Ticket,
    TicketCapabilities,
    TicketChanges,
    TicketCommentCreate,
    TicketCreate,
    TicketEvent,
    TicketPage,
    TicketUpdate,
    TicketView,
)

#: The entry point group adapters register under.
TICKET_PROVIDER_GROUP = "acex.ticket_providers"


class TicketNotFound(LookupError):
    """The provider has no such ticket, or does not show it to the caller."""


class TicketRefused(ValueError):
    """The provider would not do it: a status it has no way to, an assignee it does not know, ..."""


class TicketProviderUnavailable(RuntimeError):
    """The system behind could not be reached or answered with an error of its own."""


class TicketProvider(ABC):
    """One system that keeps tickets. Every call says who it is for (`actor`): the provider shows that actor's view,
    and writes them as the requester or the author of what they do."""

    #: The name it is chosen by (ACEX_TICKETS_PROVIDER) and its settings' prefix: lowercase letters and digits.
    name: ClassVar[str]
    #: How the system is called to people: "Fuji", "Azure DevOps".
    label: ClassVar[str]
    capabilities: ClassVar[TicketCapabilities] = TicketCapabilities()
    #: Its settings, each field read from ACEX_TICKETS_<NAME>_<FIELD>; None when it takes none.
    settings_model: ClassVar[type[BaseModel] | None] = None

    def __init__(self, settings: BaseModel | None = None):
        self.settings = settings

    @abstractmethod
    def get(self, id: str, actor: Actor) -> Ticket:
        """The ticket. Raises TicketNotFound."""

    @abstractmethod
    def list_view(self, view: TicketView, actor: Actor, limit: int = 50, cursor: str | None = None) -> TicketPage:
        """One of the lists ACE-X shows, as the actor's view, the latest changed first."""

    @abstractmethod
    def create(self, payload: TicketCreate, actor: Actor, source: str | None = None) -> Ticket:
        """Make a ticket, with the actor as its requester. `payload.entities` and `payload.fingerprint` are ACE-X's:
        a provider may show the entities in the ticket, but need not keep them."""

    @abstractmethod
    def update(self, id: str, changes: TicketUpdate, actor: Actor) -> Ticket:
        """Change the fields sent (`changes.model_fields_set`). Raises TicketNotFound, TicketRefused."""

    @abstractmethod
    def comment(self, id: str, comment: TicketCommentCreate, actor: Actor) -> TicketEvent:
        """Add a comment. Raises TicketNotFound, TicketRefused."""

    @abstractmethod
    def events(self, id: str, actor: Actor) -> list[TicketEvent]:
        """The ticket's timeline, the oldest first: only what the actor may see."""

    def get_many(self, ids: list[str], actor: Actor) -> list[Ticket]:
        """The tickets of `ids` that exist and the actor may see, in no particular order. Override it when the system
        can fetch several at once."""
        found = []
        for id in ids:
            try:
                found.append(self.get(id, actor))
            except TicketNotFound:
                continue
        return found

    def assignees(self, query: str, actor: Actor) -> list[Assignee]:
        """Whom a ticket can be assigned to, matching `query`: needs `capabilities.assignees`."""
        return []

    def changes(self, cursor: str | None) -> TicketChanges:
        """What changed in the system behind since `cursor`: needs `capabilities.changes`."""
        raise NotImplementedError(f"The ticket provider {self.name!r} does not tell what changed.")


__all__ = [
    "TICKET_PROVIDER_GROUP",
    "TicketNotFound",
    "TicketProvider",
    "TicketProviderUnavailable",
    "TicketRefused",
]
