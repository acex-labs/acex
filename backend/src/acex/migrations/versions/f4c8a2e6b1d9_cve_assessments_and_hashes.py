"""CVE assessments without a status, and applicability kept by hashes

A CVE either has an assessment or is untriaged: the status goes. A risk accepted is no longer an assessment, so those
CVEs are untriaged again, their rationale kept. The comment is the rationale and the review date is valid_until; the
history's observations that a review date passed are observations that a decision expired.

An asset gets the hash of its platform and a CVE the hash of its content; `cve_match` keeps what a CVE's content means
for each platform by the two. The CVEs' hashes, and the hashes their decisions were made against, are filled in by
the backend from what is stored; the matches are worked out again.

Revision ID: f4c8a2e6b1d9
Revises: 8d2b6e4a1f93
Create Date: 2026-12-21 12:00:00.000000

"""

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "f4c8a2e6b1d9"
down_revision: str | Sequence[str] | None = "8d2b6e4a1f93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString
MOMENT = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("asset", sa.Column("platform_hash", TEXT(), nullable=True))
    op.create_index("ix_asset_platform_hash", "asset", ["platform_hash"])
    connection = op.get_bind()
    assets = connection.execute(sa.text("SELECT id, vendor, os, os_version, hardware_model FROM asset")).all()
    for asset_id, *platform in assets:
        # As Asset.platform_digest hashes it.
        text = "\n".join(str(value) if value is not None else "" for value in platform)
        connection.execute(
            sa.text("UPDATE asset SET platform_hash = :hash WHERE id = :id"),
            {"hash": hashlib.sha256(text.encode()).hexdigest(), "id": asset_id},
        )

    op.add_column("cve", sa.Column("content_hash", TEXT(), nullable=True))
    op.add_column("cve", sa.Column("matched_hash", TEXT(), nullable=True))
    op.create_index("ix_cve_content_hash", "cve", ["content_hash"])

    op.execute(
        "UPDATE cve_state SET assessment = NULL, review_by = NULL, assessed_assets = NULL "
        "WHERE assessment = 'risk_accepted'"
    )
    op.drop_index("ix_cve_state_status", table_name="cve_state")
    with op.batch_alter_table("cve_state") as batch:
        batch.drop_column("status")
        batch.alter_column("comment", new_column_name="rationale")
        batch.alter_column("review_by", new_column_name="valid_until")
        batch.add_column(sa.Column("assessed_hash", TEXT(), nullable=True))

    op.execute(
        "UPDATE cve_event_change SET field = 'valid_until' WHERE field = 'review_by' "
        "AND event_id IN (SELECT id FROM cve_event WHERE kind = 'review_passed')"
    )
    op.execute("UPDATE cve_event SET kind = 'expired' WHERE kind = 'review_passed'")
    op.execute("DELETE FROM cve_sync_state WHERE key = 'inventory'")
    # The row whose lock one backend holds while it matches; a matching version no backend has, so all is matched.
    op.execute("INSERT INTO cve_sync_state (key, value, updated_at) VALUES ('matching', '0', CURRENT_TIMESTAMP)")

    op.create_table(
        "cve_match",
        sa.Column("cve_hash", TEXT(), primary_key=True),
        sa.Column("platform_hash", TEXT(), primary_key=True),
        sa.Column("verdict", TEXT(), nullable=False),
    )
    op.create_index("ix_cve_match_platform_hash", "cve_match", ["platform_hash"])
    op.create_table(
        "cve_platform",
        sa.Column("platform_hash", TEXT(), primary_key=True),
        sa.Column("matched_at", MOMENT, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("cve_platform")
    op.drop_index("ix_cve_match_platform_hash", table_name="cve_match")
    op.drop_table("cve_match")

    op.execute("DELETE FROM cve_sync_state WHERE key IN ('inventory', 'matching')")
    op.execute("UPDATE cve_event SET kind = 'review_passed' WHERE kind = 'expired'")
    op.execute(
        "UPDATE cve_event_change SET field = 'review_by' WHERE field = 'valid_until' "
        "AND event_id IN (SELECT id FROM cve_event WHERE kind = 'review_passed')"
    )
    with op.batch_alter_table("cve_state") as batch:
        batch.drop_column("assessed_hash")
        batch.alter_column("valid_until", new_column_name="review_by")
        batch.alter_column("rationale", new_column_name="comment")
        batch.add_column(sa.Column("status", TEXT(), nullable=False, server_default="new"))
    op.execute("UPDATE cve_state SET status = 'acknowledged' WHERE assessment IS NOT NULL")
    op.create_index("ix_cve_state_status", "cve_state", ["status"])

    op.drop_index("ix_cve_content_hash", table_name="cve")
    op.drop_column("cve", "matched_hash")
    op.drop_column("cve", "content_hash")

    op.drop_index("ix_asset_platform_hash", table_name="asset")
    op.drop_column("asset", "platform_hash")
