"""keep notification destinations and the deliveries of messages to them, and where the reports of AI agents go

Revision ID: a9d4f1c2b7e3
Revises: c7e2a9f4b6d1
Create Date: 2026-12-30 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "a9d4f1c2b7e3"
down_revision: str | Sequence[str] | None = "c7e2a9f4b6d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "notification_destination",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", TEXT(), nullable=False),
        sa.Column("kind", TEXT(), nullable=False),
        sa.Column("description", TEXT(), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("credential_id", sa.Integer(), nullable=True),
        sa.Column("host", TEXT(), nullable=True),
        sa.Column("signed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_notification_destination_name", "notification_destination", ["name"], unique=True)

    op.create_table(
        "notification_delivery",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "destination_id",
            sa.Integer(),
            sa.ForeignKey("notification_destination.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("destination_name", TEXT(), nullable=False),
        sa.Column("destination_kind", TEXT(), nullable=False),
        sa.Column("source_kind", TEXT(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("job.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_notification_delivery_destination_id", "notification_delivery", ["destination_id"])
    op.create_index("ix_notification_delivery_state", "notification_delivery", ["state"])
    op.create_index("ix_notification_delivery_source", "notification_delivery", ["source_kind", "source_id"])

    op.create_table(
        "ai_agent_destination",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("ai_agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "destination_id",
            sa.Integer(),
            sa.ForeignKey("notification_destination.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("min_severity", TEXT(), nullable=False),
        sa.UniqueConstraint("agent_id", "destination_id", name="uq_ai_agent_destination"),
    )
    op.create_index("ix_ai_agent_destination_agent_id", "ai_agent_destination", ["agent_id"])

    op.create_table(
        "ai_run_destination",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("ai_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "destination_id",
            sa.Integer(),
            sa.ForeignKey("notification_destination.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("min_severity", TEXT(), nullable=False),
        sa.UniqueConstraint("run_id", "destination_id", name="uq_ai_run_destination"),
    )
    op.create_index("ix_ai_run_destination_run_id", "ai_run_destination", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_ai_run_destination_run_id", table_name="ai_run_destination")
    op.drop_table("ai_run_destination")
    op.drop_index("ix_ai_agent_destination_agent_id", table_name="ai_agent_destination")
    op.drop_table("ai_agent_destination")
    op.drop_index("ix_notification_delivery_source", table_name="notification_delivery")
    op.drop_index("ix_notification_delivery_state", table_name="notification_delivery")
    op.drop_index("ix_notification_delivery_destination_id", table_name="notification_delivery")
    op.drop_table("notification_delivery")
    op.drop_index("ix_notification_destination_name", table_name="notification_destination")
    op.drop_table("notification_destination")
