"""who created and who last changed the objects of the inventory, and when

`created_by`, `updated_by`, `created_at` and `updated_at` on the objects people manage, `created_by` and `updated_by`
on node, which has its own times. The columns are nullable and are not filled for the rows that exist: nobody knows who
made them. Added with plain `add_column`, not a batch: on SQLite a batch rebuilds the table and drops the expression
indexes of asset and logical node.

Revision ID: a9d3e7b1c5f2
Revises: 19795628be78
Create Date: 2026-12-08 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9d3e7b1c5f2"
down_revision: str | Sequence[str] | None = "19795628be78"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The tables that get all four columns.
FULL = (
    "asset",
    "assetcluster",
    "site",
    "region",
    "availability_zone",
    "contact",
    "logicalnode",
    "credential",
    "collectionagent",
    "telemetryagent",
    "mgmt_connection",
)
#: The tables that get the two `by` columns.
BY_ONLY = ("node",)


def upgrade() -> None:
    for table in FULL + BY_ONLY:
        op.add_column(table, sa.Column("created_by", sa.String(), nullable=True))
        op.add_column(table, sa.Column("updated_by", sa.String(), nullable=True))
    for table in FULL:
        op.add_column(table, sa.Column("created_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for table in FULL:
        op.drop_column(table, "updated_at")
        op.drop_column(table, "created_at")
    for table in FULL + BY_ONLY:
        op.drop_column(table, "updated_by")
        op.drop_column(table, "created_by")
