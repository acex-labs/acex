"""remember the digest of the config a telemetry agent was last given, so that a changed one bumps its revision

Revision ID: a3c9f1d5e7b2
Revises: 4b7e2d9a1c6f
Create Date: 2026-12-11 08:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "a3c9f1d5e7b2"
down_revision: str | Sequence[str] | None = "4b7e2d9a1c6f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Empty for every agent: its next poll renders its config, stores the digest and bumps its revision once, so that
    # an agent running when this backend is rolled out gets what this backend renders.
    op.add_column("telemetryagent", sa.Column("config_digest", sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    op.drop_column("telemetryagent", "config_digest")
