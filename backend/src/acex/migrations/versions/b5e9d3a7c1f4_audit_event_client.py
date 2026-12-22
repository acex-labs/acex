"""The audit log says which client an action came through

An entry gets the client of the token it was made with (`azp`): the web interface, an agent, the AI assistant acting
for a person, or an AI client over MCP. Entries made before have none.

Revision ID: b5e9d3a7c1f4
Revises: f4c8a2e6b1d9
Create Date: 2026-12-21 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "b5e9d3a7c1f4"
down_revision: str | Sequence[str] | None = "f4c8a2e6b1d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("audit_event", sa.Column("client", sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.create_index("ix_audit_event_client", "audit_event", ["client"])


def downgrade() -> None:
    op.drop_index("ix_audit_event_client", table_name="audit_event")
    op.drop_column("audit_event", "client")
