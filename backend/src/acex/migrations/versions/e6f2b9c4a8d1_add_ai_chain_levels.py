"""keep the chains of models chosen in ACE-X for the assistant and the analysis

Revision ID: e6f2b9c4a8d1
Revises: d3b8e5a1f7c4
Create Date: 2027-01-01 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "e6f2b9c4a8d1"
down_revision: str | Sequence[str] | None = "d3b8e5a1f7c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "ai_chain_level",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task", TEXT(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("provider", TEXT(), nullable=False),
        sa.Column("model", TEXT(), nullable=False),
        sa.UniqueConstraint("task", "position", name="uq_ai_chain_level_position"),
    )
    op.create_index("ix_ai_chain_level_task", "ai_chain_level", ["task"])


def downgrade() -> None:
    op.drop_index("ix_ai_chain_level_task", table_name="ai_chain_level")
    op.drop_table("ai_chain_level")
