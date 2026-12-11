"""where each change of a node's configuration came from: the intent flow (and which job, ordered by whom) or not;
and the digest of the config each telemetry agent was last given, so that a changed one bumps its revision

Revision ID: 7c3f5a9e2d14
Revises: 4b7e2d9a1c6f
Create Date: 2026-12-11 08:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "7c3f5a9e2d14"
down_revision: str | Sequence[str] | None = "4b7e2d9a1c6f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    # Configurations stored before keep no source: where their changes came from is not known.
    with op.batch_alter_table("device_config") as table:
        table.add_column(sa.Column("source", TEXT(), nullable=True))
        table.add_column(sa.Column("job_id", sa.Integer(), nullable=True))
        table.add_column(sa.Column("actor", TEXT(), nullable=True))
    # Empty for every agent: its next poll renders its config, stores the digest and bumps its revision once, so that
    # an agent running when this backend is rolled out gets what this backend renders.
    op.add_column("telemetryagent", sa.Column("config_digest", TEXT(), nullable=True))


def downgrade() -> None:
    op.drop_column("telemetryagent", "config_digest")
    with op.batch_alter_table("device_config") as table:
        table.drop_column("actor")
        table.drop_column("job_id")
        table.drop_column("source")
