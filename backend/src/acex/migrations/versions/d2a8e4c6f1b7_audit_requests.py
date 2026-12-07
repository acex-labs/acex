"""let the audit log hold the calls made to the API

Revision ID: d2a8e4c6f1b7
Revises: b7d3f9a1c5e8
Create Date: 2026-12-07 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "d2a8e4c6f1b7"
down_revision: str | Sequence[str] | None = "b7d3f9a1c5e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.add_column("audit_event", sa.Column("method", TEXT(), nullable=True))
    op.add_column("audit_event", sa.Column("route", TEXT(), nullable=True))
    op.add_column("audit_event", sa.Column("path_params", TEXT(), nullable=True))
    op.add_column("audit_event", sa.Column("status", sa.Integer(), nullable=True))
    op.add_column("audit_event", sa.Column("session_id", TEXT(), nullable=True))
    op.add_column("audit_event", sa.Column("last_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("audit_event", sa.Column("count", sa.Integer(), nullable=True))
    op.create_index("ix_audit_event_method", "audit_event", ["method"])
    op.create_index("ix_audit_event_session_id", "audit_event", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_audit_event_session_id", table_name="audit_event")
    op.drop_index("ix_audit_event_method", table_name="audit_event")
    with op.batch_alter_table("audit_event") as batch:
        batch.drop_column("count")
        batch.drop_column("last_at")
        batch.drop_column("session_id")
        batch.drop_column("status")
        batch.drop_column("path_params")
        batch.drop_column("route")
        batch.drop_column("method")
