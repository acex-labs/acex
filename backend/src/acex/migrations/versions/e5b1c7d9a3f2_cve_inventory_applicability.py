"""CVEs worked out against the inventory, with their handling and history

The CVE tables are made again. A CVE no longer keeps NVD's raw record: the fields a scan keeps are columns, its
weaknesses, references and vulnerable configurations have tables of their own, and its applicability to the
inventory is kept with it. What people decide about a CVE has a row of its own, and its history a table. The CVEs
fetched before are dropped; a discovery fetches them again.

Revision ID: e5b1c7d9a3f2
Revises: a7c3e9f1b5d2
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "e5b1c7d9a3f2"
down_revision: str | Sequence[str] | None = "a7c3e9f1b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString
MOMENT = sa.DateTime(timezone=True)


def cve_fk(primary_key: bool = False) -> sa.Column:
    return sa.Column(
        "cve_id", sa.Integer(), sa.ForeignKey("cve.id", ondelete="CASCADE"), primary_key=primary_key, nullable=False
    )


def upgrade() -> None:
    op.drop_table("sync_state")
    op.drop_table("cve_state")
    op.drop_table("cve")

    op.create_table(
        "cve",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cve_id", TEXT(), nullable=False),
        sa.Column("published", MOMENT, nullable=True),
        sa.Column("last_modified", MOMENT, nullable=True),
        sa.Column("vuln_status", TEXT(), nullable=True),
        sa.Column("description", TEXT(), nullable=True),
        sa.Column("cvss_version", TEXT(), nullable=True),
        sa.Column("cvss_score", sa.Float(), nullable=True),
        sa.Column("base_severity", TEXT(), nullable=True),
        sa.Column("cvss_vector", TEXT(), nullable=True),
        sa.Column("kev_added", sa.Date(), nullable=True),
        sa.Column("kev_due", sa.Date(), nullable=True),
        sa.Column("kev_action", TEXT(), nullable=True),
        sa.Column("applicability", TEXT(), nullable=False),
        sa.Column("affected_assets", sa.Integer(), nullable=False),
        sa.Column("evaluated_at", MOMENT, nullable=True),
        sa.Column("created_at", MOMENT, nullable=False),
        sa.Column("updated_at", MOMENT, nullable=True),
    )
    op.create_index("ix_cve_cve_id", "cve", ["cve_id"], unique=True)
    for column in ("published", "last_modified", "cvss_score", "applicability", "created_at"):
        op.create_index(f"ix_cve_{column}", "cve", [column])

    op.create_table(
        "cve_cwe",
        cve_fk(primary_key=True),
        sa.Column("cwe", TEXT(), primary_key=True),
    )
    op.create_table(
        "cve_reference",
        sa.Column("id", sa.Integer(), primary_key=True),
        cve_fk(),
        sa.Column("url", TEXT(), nullable=False),
        sa.Column("tags", TEXT(), nullable=False),
    )
    op.create_table(
        "cve_cpe_match",
        sa.Column("id", sa.Integer(), primary_key=True),
        cve_fk(),
        sa.Column("configuration", sa.Integer(), nullable=False),
        sa.Column("configuration_operator", TEXT(), nullable=False),
        sa.Column("configuration_negate", sa.Boolean(), nullable=False),
        sa.Column("node", sa.Integer(), nullable=False),
        sa.Column("node_operator", TEXT(), nullable=False),
        sa.Column("node_negate", sa.Boolean(), nullable=False),
        sa.Column("criteria", TEXT(), nullable=False),
        sa.Column("part", TEXT(), nullable=False),
        sa.Column("vendor", TEXT(), nullable=False),
        sa.Column("product", TEXT(), nullable=False),
        sa.Column("version", TEXT(), nullable=False),
        sa.Column("update", TEXT(), nullable=False),
        sa.Column("vulnerable", sa.Boolean(), nullable=False),
        sa.Column("version_start_including", TEXT(), nullable=True),
        sa.Column("version_start_excluding", TEXT(), nullable=True),
        sa.Column("version_end_including", TEXT(), nullable=True),
        sa.Column("version_end_excluding", TEXT(), nullable=True),
    )
    op.create_table(
        "cve_state",
        cve_fk(primary_key=True),
        sa.Column("status", TEXT(), nullable=False),
        sa.Column("assessment", TEXT(), nullable=True),
        sa.Column("comment", TEXT(), nullable=True),
        sa.Column("review_by", sa.Date(), nullable=True),
        sa.Column("assessed_assets", sa.Integer(), nullable=True),
        sa.Column("updated_by", TEXT(), nullable=True),
        sa.Column("updated_at", MOMENT, nullable=True),
    )
    op.create_table(
        "cve_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        cve_fk(),
        sa.Column("at", MOMENT, nullable=False),
        sa.Column("actor", TEXT(), nullable=False),
        sa.Column("kind", TEXT(), nullable=False),
        sa.Column("message", TEXT(), nullable=False),
    )
    op.create_table(
        "cve_event_change",
        sa.Column(
            "event_id",
            sa.Integer(),
            sa.ForeignKey("cve_event.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("field", TEXT(), primary_key=True),
        sa.Column("old_value", TEXT(), nullable=True),
        sa.Column("new_value", TEXT(), nullable=True),
    )
    op.create_table(
        "cve_sync_state",
        sa.Column("key", TEXT(), primary_key=True),
        sa.Column("value", TEXT(), nullable=False),
        sa.Column("updated_at", MOMENT, nullable=False),
    )
    for table in ("cve_cwe", "cve_reference", "cve_cpe_match", "cve_state", "cve_event"):
        op.create_index(f"ix_{table}_cve_id", table, ["cve_id"])
    for column in ("vendor", "product"):
        op.create_index(f"ix_cve_cpe_match_{column}", "cve_cpe_match", [column])
    for column in ("status", "assessment"):
        op.create_index(f"ix_cve_state_{column}", "cve_state", [column])


def downgrade() -> None:
    for table in (
        "cve_sync_state",
        "cve_event_change",
        "cve_event",
        "cve_state",
        "cve_cpe_match",
        "cve_reference",
        "cve_cwe",
        "cve",
    ):
        op.drop_table(table)

    op.create_table(
        "cve",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cve_id", TEXT(), nullable=False),
        sa.Column("published", MOMENT, nullable=True),
        sa.Column("last_modified", MOMENT, nullable=True),
        sa.Column("description", TEXT(), nullable=True),
        sa.Column("cvss_score", sa.Float(), nullable=True),
        sa.Column("base_severity", TEXT(), nullable=True),
        sa.Column("raw", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
        sa.Column("created_at", MOMENT, nullable=False),
        sa.Column("updated_at", MOMENT, nullable=True),
    )
    op.create_index("ix_cve_cve_id", "cve", ["cve_id"], unique=True)
    for column in ("published", "last_modified", "created_at"):
        op.create_index(f"ix_cve_{column}", "cve", [column])
    op.create_table(
        "cve_state",
        sa.Column("cve_id", TEXT(), sa.ForeignKey("cve.cve_id"), primary_key=True),
        sa.Column("status", TEXT(), nullable=False),
        sa.Column("updated_at", MOMENT, nullable=False),
    )
    op.create_table(
        "sync_state",
        sa.Column("key", TEXT(), primary_key=True),
        sa.Column("last_sync", MOMENT, nullable=False),
    )
