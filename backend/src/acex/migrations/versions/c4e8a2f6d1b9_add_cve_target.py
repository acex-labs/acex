"""add cve_target: CPE products people added to those CVEs are fetched for

Revision ID: c4e8a2f6d1b9
Revises: b7d3f9a1c5e8
Create Date: 2026-12-06 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "c4e8a2f6d1b9"
down_revision: str | Sequence[str] | None = "b7d3f9a1c5e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cve_target",
        sa.Column("cpe", sqlmodel.sql.sqltypes.AutoString(), primary_key=True),
        sa.Column("created_by", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("cve_target")
