"""add the audit log: who did what

Revision ID: b7d3f9a1c5e8
Revises: e5b1c7d9a3f2
Create Date: 2026-12-03 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "b7d3f9a1c5e8"
down_revision: str | Sequence[str] | None = "e5b1c7d9a3f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "audit_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", TEXT(), nullable=False),
        sa.Column("action", TEXT(), nullable=False),
        sa.Column("subject_type", TEXT(), nullable=True),
        sa.Column("subject_id", TEXT(), nullable=True),
        sa.Column("subject_label", TEXT(), nullable=True),
        sa.Column("summary", TEXT(), nullable=False),
    )
    for column in ("at", "actor", "action"):
        op.create_index(f"ix_audit_event_{column}", "audit_event", [column])
    op.create_index("ix_audit_event_subject", "audit_event", ["subject_type", "subject_id"])
    op.create_table(
        "audit_change",
        sa.Column(
            "event_id",
            sa.Integer(),
            sa.ForeignKey("audit_event.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("field", TEXT(), primary_key=True),
        sa.Column("old_value", TEXT(), nullable=True),
        sa.Column("new_value", TEXT(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("audit_change")
    op.drop_table("audit_event")
