"""keep the runs of AI agents: their state between steps, their transcript, their reports and the nodes, sites and
regions they asked about

Revision ID: c7e2a9f4b6d1
Revises: dfbd81c0e51b
Create Date: 2026-12-29 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "c7e2a9f4b6d1"
down_revision: str | Sequence[str] | None = "dfbd81c0e51b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "ai_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("ai_agent.id", ondelete="SET NULL"), nullable=True),
        sa.Column("agent_name", TEXT(), nullable=False),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("job.id", ondelete="SET NULL"), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("acex_version", TEXT(), nullable=False),
        sa.Column("started_by", TEXT(), nullable=False),
        sa.Column("trigger", TEXT(), nullable=False, server_default="manual"),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("loop_phase", TEXT(), nullable=True),
        sa.Column("loop_rounds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("loop_corrections", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("loop_used_tools", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("loop_closing_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("loop_answered", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("provider", TEXT(), nullable=True),
        sa.Column("model", TEXT(), nullable=True),
        sa.Column("reasoning_effort", TEXT(), nullable=True),
        sa.Column("rounds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("currency", TEXT(), nullable=True),
        sa.Column("max_rounds", sa.Integer(), nullable=False),
        sa.Column("max_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("severity", TEXT(), nullable=True),
    )
    op.create_index("ix_ai_run_agent_id", "ai_run", ["agent_id"])
    op.create_index("ix_ai_run_state", "ai_run", ["state"])
    op.create_index("ix_ai_run_created_at", "ai_run", ["created_at"])

    op.create_table(
        "ai_finding",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("ai_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("severity", TEXT(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("suggested_action", sa.Text(), nullable=True),
    )
    op.create_index("ix_ai_finding_run_id", "ai_finding", ["run_id"])
    op.create_table(
        "ai_finding_node",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("finding_id", sa.Integer(), sa.ForeignKey("ai_finding.id", ondelete="CASCADE"), nullable=False),
        sa.Column("node_id", sa.Integer(), nullable=False),
        sa.UniqueConstraint("finding_id", "node_id", name="uq_ai_finding_node"),
    )
    op.create_index("ix_ai_finding_node_finding_id", "ai_finding_node", ["finding_id"])
    op.create_index("ix_ai_finding_node_node_id", "ai_finding_node", ["node_id"])

    op.create_table(
        "ai_run_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("ai_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("role", TEXT(), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("provider_state", sa.Text(), nullable=True),
        sa.Column("call_id", TEXT(), nullable=True),
        sa.Column("tool_name", TEXT(), nullable=True),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("status", TEXT(), nullable=True),
        sa.Column("state", TEXT(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("provider", TEXT(), nullable=True),
        sa.Column("model", TEXT(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("currency", TEXT(), nullable=True),
        sa.UniqueConstraint("run_id", "seq", name="uq_ai_run_event_seq"),
    )
    op.create_table(
        "ai_run_tool_call",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("ai_run_event.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("call_id", TEXT(), nullable=False),
        sa.Column("name", TEXT(), nullable=False),
        sa.Column("arguments", sa.Text(), nullable=True),
        sa.Column("raw_arguments", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_ai_run_tool_call_event_id", "ai_run_tool_call", ["event_id"])
    op.create_table(
        "ai_run_plan_step",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("ai_run_event.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("tool", TEXT(), nullable=True),
    )
    op.create_index("ix_ai_run_plan_step_event_id", "ai_run_plan_step", ["event_id"])

    op.create_table(
        "ai_run_entity",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("ai_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", TEXT(), nullable=False),
        sa.Column("ref", TEXT(), nullable=False),
        sa.UniqueConstraint("run_id", "kind", "ref", name="uq_ai_run_entity"),
    )
    op.create_index("ix_ai_run_entity_ref", "ai_run_entity", ["kind", "ref"])


def downgrade() -> None:
    op.drop_index("ix_ai_run_entity_ref", table_name="ai_run_entity")
    op.drop_table("ai_run_entity")
    op.drop_index("ix_ai_run_plan_step_event_id", table_name="ai_run_plan_step")
    op.drop_table("ai_run_plan_step")
    op.drop_index("ix_ai_run_tool_call_event_id", table_name="ai_run_tool_call")
    op.drop_table("ai_run_tool_call")
    op.drop_table("ai_run_event")
    op.drop_index("ix_ai_finding_node_node_id", table_name="ai_finding_node")
    op.drop_index("ix_ai_finding_node_finding_id", table_name="ai_finding_node")
    op.drop_table("ai_finding_node")
    op.drop_index("ix_ai_finding_run_id", table_name="ai_finding")
    op.drop_table("ai_finding")
    op.drop_index("ix_ai_run_created_at", table_name="ai_run")
    op.drop_index("ix_ai_run_state", table_name="ai_run")
    op.drop_index("ix_ai_run_agent_id", table_name="ai_run")
    op.drop_table("ai_run")
