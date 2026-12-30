"""Who created an object, who last changed it, and when.

`Authored` adds the four columns `created_by`, `updated_by`, `created_at` and `updated_at` to a table model;
`AuthoredBy` adds only the two `by` columns, for a table that keeps its own times (node). A listener fills them from the
acting user of the request (`ACTOR`, bound by `acex.api.actor.bind_actor`), so no manager has to.

The columns are SQLAlchemy columns that the mixins declare, not pydantic fields of the model. That keeps them out of
every request body (several services take the table class as the body, and `DatabasePlugin.update` does a `setattr` for
each key in it) and out of the Create and Update schemas. For the same reason the mixins carry no annotation, which
pydantic would collect as a field: the columns an edit does not count for are listed in `OPERATIONAL` below, not on the
model.

Values are the last writer, not a history. `audit_event` is the history.
"""

from __future__ import annotations

import datetime as dt
from contextvars import ContextVar

import sqlalchemy as sa
from sqlalchemy import event, inspect
from sqlalchemy.orm import declared_attr
from sqlalchemy.orm.attributes import set_attribute

#: The actor of what ACEX does by itself; `acex.audit.SYSTEM` is the same string. Not imported from there, because the
#: audit log imports the models.
SYSTEM = "system"

#: The user acting in the request being served, as `acex.api.auth.actor_of` names them. None outside a request:
#: background loops and startup.
ACTOR: ContextVar[str | None] = ContextVar("acex_actor", default=None)
#: The client the request came through, as the token's `azp` names it: the web interface, an agent, the AI assistant or
#: an AI client over MCP. None outside a request.
CLIENT: ContextVar[str | None] = ContextVar("acex_client", default=None)

AUDIT_FIELDS = ("created_by", "updated_by", "created_at", "updated_at")

#: Per table, the columns that machines write as part of their work (an agent's poll and acknowledgement, a ZTP step).
#: Changing them is not an edit of the object by a person, so it never touches `updated_by`.
#: The revision of an agent moves whenever a node it covers is edited, so that counts as the agents' work too.
_AGENT_WORK = ("config_revision", "acked_revision", "acked_at", "agent_version", "build_id", "build_ref")
OPERATIONAL: dict[str, frozenset[str]] = {
    "node": frozenset({"provision_status", "ztp_previous_status"}),
    "collectionagent": frozenset({*_AGENT_WORK, "last_manifest_poll"}),
    "telemetryagent": frozenset({*_AGENT_WORK, "last_config_poll", "config_digest"}),
    # Checking an AI agent's identity records what was found; it is not an edit of the agent.
    "ai_agent": frozenset({"verified_at", "verification_error"}),
}


class AuthoredBy:
    """`created_by` and `updated_by`, for a table that has its own `created_at` and `updated_at`."""

    @declared_attr
    def created_by(cls):
        return sa.Column(sa.String(), nullable=True)

    @declared_attr
    def updated_by(cls):
        return sa.Column(sa.String(), nullable=True)


class Authored(AuthoredBy):
    """The four columns."""

    @declared_attr
    def created_at(cls):
        return sa.Column(sa.DateTime(timezone=True), nullable=True)

    @declared_attr
    def updated_at(cls):
        return sa.Column(sa.DateTime(timezone=True), nullable=True)


def audit_of(row) -> dict:
    """The four values of a row, a response or a dict, None for one it does not have.

    For building a response from a model that is not the table row: `Response(**data, **audit_of(row))`.
    """
    get = row.get if isinstance(row, dict) else lambda key: getattr(row, key, None)
    return {key: get(key) for key in AUDIT_FIELDS}


def dump_with_audit(row) -> dict:
    """`row.model_dump()` together with the four values, to build a response that adds to the row:
    `Response(**dump_with_audit(row), regions=regions)`.

    A table's own `model_dump()` leaves them out, because they are columns and not fields, and a response built from it
    would show them as None without saying so.
    """
    return {**row.model_dump(), **audit_of(row)}


def touch(session, row) -> None:
    """Mark `row` as changed by the acting user, for a change the listener cannot see because it is not on the row: the
    fields of a credential, the members of a cluster, the nodes of an agent.

    Does nothing outside a request. Call it only when the children really changed, since it also moves `updated_at`.
    """
    actor = ACTOR.get()
    if row is None or actor is None:
        return
    _stamp(row, actor)
    session.add(row)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _stamp(target, actor: str) -> None:
    set_attribute(target, "updated_by", actor)
    if isinstance(target, Authored):
        set_attribute(target, "updated_at", _now())


def _on_insert(mapper, connection, target) -> None:
    # A value that was given wins: an import may name its own author. A row that only has a creator gets that creator
    # as its last editor too, so that a new object never shows a "Created" without an "Updated".
    if target.created_by is None:
        set_attribute(target, "created_by", ACTOR.get() or SYSTEM)
    if target.updated_by is None:
        set_attribute(target, "updated_by", target.created_by)
    if isinstance(target, Authored):
        if target.created_at is None:
            set_attribute(target, "created_at", _now())
        if target.updated_at is None:
            set_attribute(target, "updated_at", target.created_at)


def _set_by_hand(state) -> bool:
    """Whether the code that is saving the row has set its last editor itself, with `touch` or by naming one."""
    names = ("updated_by", "updated_at") if isinstance(state.object, Authored) else ("updated_by",)
    return any(state.attrs[name].history.has_changes() for name in names)


def _edited(state) -> bool:
    """Whether a column that counts for an edit has really changed. The frontend sends back every field it was shown,
    and the listener runs for the unchanged ones too, so the history has to be asked."""
    skip = set(AUDIT_FIELDS) | OPERATIONAL.get(state.mapper.local_table.name, frozenset())
    return any(
        state.attrs[column.key].history.has_changes() for column in state.mapper.column_attrs if column.key not in skip
    )


def _on_update(mapper, connection, target) -> None:
    actor = ACTOR.get()
    if actor is None:
        return  # outside a request, nobody is the editor
    state = inspect(target)
    if not _set_by_hand(state) and _edited(state):
        _stamp(target, actor)


# On the mixins and not on SQLModel: the tables that already have these columns keep filling them in their managers.
event.listen(AuthoredBy, "before_insert", _on_insert, propagate=True)
event.listen(AuthoredBy, "before_update", _on_update, propagate=True)
