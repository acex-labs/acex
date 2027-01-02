"""keep the sessions that end in the session proxy, and the lines typed in them

Revision ID: e4a8c2d6b9f1
Revises: c7d2e9f4a1b8
Create Date: 2027-01-01 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "e4a8c2d6b9f1"
down_revision: str | Sequence[str] | None = "c7d2e9f4a1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "ssh_session",
        sa.Column("id", sa.String(length=128), primary_key=True),
        sa.Column("actor", TEXT(), nullable=False),
        sa.Column("node_id", sa.Integer(), nullable=False),
        sa.Column("hostname", TEXT(), nullable=False),
        sa.Column("agent_id", TEXT(), nullable=False),
        sa.Column("target", TEXT(), nullable=False),
        sa.Column("mode", TEXT(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attached_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("close_reason", sa.String(length=100), nullable=True),
        sa.Column("commands", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_ssh_session_actor", "ssh_session", ["actor"])
    op.create_index("ix_ssh_session_node_id", "ssh_session", ["node_id"])
    op.create_index("ix_ssh_session_opened_at", "ssh_session", ["opened_at"])
    op.create_index("ix_ssh_session_actor_opened", "ssh_session", ["actor", "opened_at"])

    op.create_table(
        "ssh_session_command",
        sa.Column("session_id", sa.String(length=128), sa.ForeignKey("ssh_session.id", ondelete="CASCADE")),
        sa.Column("seq", sa.Integer(), autoincrement=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("line", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("session_id", "seq"),
    )


def downgrade() -> None:
    op.drop_table("ssh_session_command")
    op.drop_index("ix_ssh_session_actor_opened", table_name="ssh_session")
    op.drop_index("ix_ssh_session_opened_at", table_name="ssh_session")
    op.drop_index("ix_ssh_session_node_id", table_name="ssh_session")
    op.drop_index("ix_ssh_session_actor", table_name="ssh_session")
    op.drop_table("ssh_session")
