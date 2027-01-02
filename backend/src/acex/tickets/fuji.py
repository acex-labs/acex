"""The `fuji` ticket provider: the tickets are kept in Acebit's Fuji, reached through its REST interface.

A STUB: the settings and the shape are here, the calls to Fuji are not. Each method says what it is to do; until it
does, it raises NotImplementedError, which the API answers as 501.

How it is meant to work (see docs/guides/tickets.md):

- It logs in as a system account: ACEX_TICKETS_FUJI_TOKEN, a token that Fuji scopes, ideally, to one customer.
  ACEX_TICKETS_FUJI_CUSTOMER names the customer when the token is not scoped to one.
- Every call carries the `actor` ACE-X took from the caller's verified token. Fuji is to write them as the requester
  of a ticket they make and the author of what they do (name and e-mail), since the token is not theirs.
- A customer sees only what Fuji lets the token see: Fuji, not ACE-X, keeps internal notes from them. Events that are
  internal come back with `visibility=internal`, if at all.
- `changes` is how ACE-X learns of what was done in Fuji (a customer's ACE-X may be behind a firewall, so ACE-X asks
  rather than being called): set `capabilities.changes` once it works.
"""

import builtins

from acex_devkit.tickets import (
    Actor,
    Assignee,
    Ticket,
    TicketCapabilities,
    TicketChanges,
    TicketCommentCreate,
    TicketCreate,
    TicketEvent,
    TicketPage,
    TicketProvider,
    TicketUpdate,
    TicketView,
)
from pydantic import BaseModel, SecretStr


class FujiSettings(BaseModel):
    """ACEX_TICKETS_FUJI_<FIELD>."""

    #: Fuji's REST interface, e.g. https://fuji.acebit.se/api.
    base_url: str
    #: The system account's token.
    token: SecretStr
    #: The customer the tickets are made for, when the token is not scoped to one.
    customer: str | None = None
    verify_ssl: bool = True
    timeout_seconds: float = 15.0


class FujiTicketProvider(TicketProvider):
    name = "fuji"
    label = "Fuji"
    # To be set to what Fuji can do once the calls are written.
    capabilities = TicketCapabilities(comments=True, internal_comments=False, assignment=True)
    settings_model = FujiSettings

    def get(self, id: str, actor: Actor) -> Ticket:
        """GET the ticket; map its status, priority, requester and assignee onto the models, and set `url` to its page
        in Fuji. A ticket Fuji does not have, or does not show the token: TicketNotFound."""
        raise self.missing("get")

    def get_many(self, ids: builtins.list[str], actor: Actor) -> builtins.list[Ticket]:
        """One call for several tickets, if Fuji has one; the default asks for each in turn."""
        return super().get_many(ids, actor)

    def list_view(self, view: TicketView, actor: Actor, limit: int = 50, cursor: str | None = None) -> TicketPage:
        """The customer's tickets: `assigned` those assigned to the actor (by e-mail) or their groups, `requested` those
        they asked for, `open` and `all` as the token sees them. Fuji's paging token as `cursor`."""
        raise self.missing("list_view")

    def create(self, payload: TicketCreate, actor: Actor, source: str | None = None) -> Ticket:
        """POST a ticket for the customer, with the actor as its requester (name, e-mail) and `source` when a machine
        made it. The entities can go in the description, as node names with links to ACE-X."""
        raise self.missing("create")

    def update(self, id: str, changes: TicketUpdate, actor: Actor) -> Ticket:
        """Change the fields sent (`changes.model_fields_set`), mapping the status onto Fuji's own. What Fuji refuses:
        TicketRefused."""
        raise self.missing("update")

    def comment(self, id: str, comment: TicketCommentCreate, actor: Actor) -> TicketEvent:
        """Add a comment, written by the actor. A customer's comment is public."""
        raise self.missing("comment")

    def events(self, id: str, actor: Actor) -> builtins.list[TicketEvent]:
        """The timeline the token may see, the oldest first."""
        raise self.missing("events")

    def assignees(self, query: str, actor: Actor) -> builtins.list[Assignee]:
        """People and groups of Fuji a ticket of the customer can be given to; set `capabilities.assignees`."""
        return []

    def changes(self, cursor: str | None) -> TicketChanges:
        """The customer's tickets changed since `cursor`, with their new events; set `capabilities.changes`. Mark the
        events Fuji says were made by the account of `settings.token` `through_acex`, and give an assignee that is a
        user standing for an ACE-X agent as `Assignee(kind=agent, ref=<the agent's name in ACE-X>)`."""
        raise self.missing("changes")

    def missing(self, method: str) -> NotImplementedError:
        return NotImplementedError(f"The Fuji ticket provider does not implement {method} yet.")


__all__ = ["FujiSettings", "FujiTicketProvider"]
