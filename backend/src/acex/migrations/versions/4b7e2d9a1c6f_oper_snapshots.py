"""keep the operational state drivers read from nodes, the latest snapshot per node and kind

Revision ID: 4b7e2d9a1c6f
Revises: 19795628be78
Create Date: 2026-12-10 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "4b7e2d9a1c6f"
down_revision: str | Sequence[str] | None = "19795628be78"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString
_JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "oper_snapshot",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("node_id", sa.Integer(), sa.ForeignKey("node.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", TEXT(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hash", TEXT(), nullable=False),
        sa.Column("data", _JSON, nullable=False),
        sa.UniqueConstraint("node_id", "kind", name="uq_oper_snapshot_node_kind"),
    )
    op.create_index("ix_oper_snapshot_kind", "oper_snapshot", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_oper_snapshot_kind", table_name="oper_snapshot")
    op.drop_table("oper_snapshot")
