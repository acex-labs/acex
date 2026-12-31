"""keep the skills of the AI and the agents they are assigned to

Revision ID: d3b8e5a1f7c4
Revises: a9d4f1c2b7e3
Create Date: 2026-12-31 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "d3b8e5a1f7c4"
down_revision: str | Sequence[str] | None = "a9d4f1c2b7e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "ai_skill",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", TEXT(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False, server_default=""),
        sa.Column("all_ai", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("source", TEXT(), nullable=False, server_default="local"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_ai_skill_name", "ai_skill", ["name"], unique=True)

    op.create_table(
        "ai_skill_agent",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("skill_id", sa.Integer(), sa.ForeignKey("ai_skill.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("ai_agent.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("skill_id", "agent_id", name="uq_ai_skill_agent"),
    )
    op.create_index("ix_ai_skill_agent_skill_id", "ai_skill_agent", ["skill_id"])
    op.create_index("ix_ai_skill_agent_agent_id", "ai_skill_agent", ["agent_id"])


def downgrade() -> None:
    op.drop_index("ix_ai_skill_agent_agent_id", table_name="ai_skill_agent")
    op.drop_index("ix_ai_skill_agent_skill_id", table_name="ai_skill_agent")
    op.drop_table("ai_skill_agent")
    op.drop_index("ix_ai_skill_name", table_name="ai_skill")
    op.drop_table("ai_skill")
