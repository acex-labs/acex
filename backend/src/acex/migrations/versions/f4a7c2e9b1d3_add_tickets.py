"""keep tickets: those of the local provider, and what ACE-X keeps beside any provider's

Beside the tickets of any provider: the nodes and sites they concern, their fingerprints, and what the notification
destinations hear of them.

Revision ID: f4a7c2e9b1d3
Revises: e6f2b9c4a8d1
Create Date: 2027-01-01 14:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "f4a7c2e9b1d3"
down_revision: str | Sequence[str] | None = "e6f2b9c4a8d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString
WHEN = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "ticket",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", TEXT(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("priority", TEXT(), nullable=False),
        sa.Column("requester_kind", TEXT(), nullable=False),
        sa.Column("requester_name", TEXT(), nullable=False),
        sa.Column("requester_email", TEXT(), nullable=True),
        sa.Column("requester_ref", TEXT(), nullable=True),
        sa.Column("assignee_kind", TEXT(), nullable=True),
        sa.Column("assignee_ref", TEXT(), nullable=True),
        sa.Column("assignee_name", TEXT(), nullable=True),
        sa.Column("source", TEXT(), nullable=True),
        sa.Column("created_at", WHEN, nullable=False),
        sa.Column("updated_at", WHEN, nullable=False),
    )
    op.create_index("ix_ticket_status", "ticket", ["status"])
    op.create_index("ix_ticket_requester_email", "ticket", ["requester_email"])
    op.create_index("ix_ticket_assignee_ref", "ticket", ["assignee_ref"])

    op.create_table(
        "ticket_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ticket_id", sa.Integer(), sa.ForeignKey("ticket.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", TEXT(), nullable=False),
        sa.Column("visibility", TEXT(), nullable=False),
        sa.Column("author_kind", TEXT(), nullable=False),
        sa.Column("author_name", TEXT(), nullable=False),
        sa.Column("author_email", TEXT(), nullable=True),
        sa.Column("author_ref", TEXT(), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("old_value", TEXT(), nullable=True),
        sa.Column("new_value", TEXT(), nullable=True),
        sa.Column("at", WHEN, nullable=False),
    )
    op.create_index("ix_ticket_event_ticket_id", "ticket_event", ["ticket_id"])

    op.create_table(
        "ticket_link",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", TEXT(), nullable=False),
        sa.Column("external_id", TEXT(), nullable=False),
        sa.Column("fingerprint", TEXT(), nullable=True),
        sa.Column("source", TEXT(), nullable=True),
        sa.Column("audience", TEXT(), nullable=False, server_default="private"),
        sa.Column("created_at", WHEN, nullable=False),
        sa.UniqueConstraint("provider", "external_id", name="uq_ticket_link_ticket"),
    )
    op.create_index("ix_ticket_link_fingerprint", "ticket_link", ["fingerprint"])

    op.create_table(
        "ticket_link_entity",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("link_id", sa.Integer(), sa.ForeignKey("ticket_link.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", TEXT(), nullable=False),
        sa.Column("ref", TEXT(), nullable=False),
        sa.UniqueConstraint("link_id", "kind", "ref", name="uq_ticket_link_entity"),
    )
    op.create_index("ix_ticket_link_entity_link_id", "ticket_link_entity", ["link_id"])
    op.create_index("ix_ticket_link_entity_ref", "ticket_link_entity", ["ref"])

    op.create_table(
        "ticket_notification_rule",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "destination_id",
            sa.Integer(),
            sa.ForeignKey("notification_destination.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("created", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("commented", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("assigned", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("repeated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("internal", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("min_priority", TEXT(), nullable=False, server_default="low"),
    )

    op.create_table(
        "ticket_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("link_id", sa.Integer(), sa.ForeignKey("ticket_link.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("ai_run.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("agent_name", TEXT(), nullable=False),
        sa.Column("woken_by", TEXT(), nullable=False),
        sa.Column("outcome", TEXT(), nullable=True),
        sa.Column("pending_by", TEXT(), nullable=True),
        sa.Column("created_at", WHEN, nullable=False),
    )
    op.create_index("ix_ticket_run_link_id", "ticket_run", ["link_id"])

    op.create_table(
        "ticket_cursor",
        sa.Column("provider", TEXT(), primary_key=True),
        sa.Column("cursor", TEXT(), nullable=False),
        sa.Column("updated_at", WHEN, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ticket_cursor")
    op.drop_index("ix_ticket_run_link_id", table_name="ticket_run")
    op.drop_table("ticket_run")
    op.drop_table("ticket_notification_rule")
    op.drop_index("ix_ticket_link_entity_ref", table_name="ticket_link_entity")
    op.drop_index("ix_ticket_link_entity_link_id", table_name="ticket_link_entity")
    op.drop_table("ticket_link_entity")
    op.drop_index("ix_ticket_link_fingerprint", table_name="ticket_link")
    op.drop_table("ticket_link")
    op.drop_index("ix_ticket_event_ticket_id", table_name="ticket_event")
    op.drop_table("ticket_event")
    op.drop_index("ix_ticket_assignee_ref", table_name="ticket")
    op.drop_index("ix_ticket_requester_email", table_name="ticket")
    op.drop_index("ix_ticket_status", table_name="ticket")
    op.drop_table("ticket")
