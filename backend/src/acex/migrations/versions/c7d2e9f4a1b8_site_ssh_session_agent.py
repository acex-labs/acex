"""A site names the agent that opens SSH sessions to its devices

One agent per site, its jumphost, shared by every node of the site. The name is part of the queue the job for a
session goes to. A site with none cannot be reached for a session.

Revision ID: c7d2e9f4a1b8
Revises: d3b8e5a1f7c4
Create Date: 2026-12-30 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "c7d2e9f4a1b8"
down_revision: str | Sequence[str] | None = "d3b8e5a1f7c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("site", sa.Column("ssh_session_agent", sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("site") as batch:
        batch.drop_column("ssh_session_agent")
