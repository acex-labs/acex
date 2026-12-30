"""keep AI agents: their persona, chain of models, limits and the client they log in as; and the organization context
that every AI is told

Revision ID: dfbd81c0e51b
Revises: b5e9d3a7c1f4
Create Date: 2026-12-28 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "dfbd81c0e51b"
down_revision: str | Sequence[str] | None = "b5e9d3a7c1f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "ai_agent",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", TEXT(), nullable=False),
        sa.Column("description", TEXT(), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("system_prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_rounds", sa.Integer(), nullable=True),
        sa.Column("max_tokens", sa.Integer(), nullable=True),
        sa.Column("max_seconds", sa.Integer(), nullable=True),
        sa.Column("client_id", TEXT(), nullable=False),
        sa.Column("credential_id", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_error", TEXT(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_ai_agent_name", "ai_agent", ["name"], unique=True)
    op.create_index("ix_ai_agent_client_id", "ai_agent", ["client_id"], unique=True)
    op.create_table(
        "ai_agent_model",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("ai_agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("provider", TEXT(), nullable=False),
        sa.Column("model", TEXT(), nullable=False),
        sa.Column("reasoning_effort", TEXT(), nullable=True),
        sa.UniqueConstraint("agent_id", "position", name="uq_ai_agent_model_position"),
    )
    op.create_index("ix_ai_agent_model_agent_id", "ai_agent_model", ["agent_id"])
    op.create_table(
        "ai_organization_context",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("ai_organization_context")
    op.drop_index("ix_ai_agent_model_agent_id", table_name="ai_agent_model")
    op.drop_table("ai_agent_model")
    op.drop_index("ix_ai_agent_client_id", table_name="ai_agent")
    op.drop_index("ix_ai_agent_name", table_name="ai_agent")
    op.drop_table("ai_agent")
