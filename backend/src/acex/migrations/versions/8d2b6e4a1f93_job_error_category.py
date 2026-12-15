"""job.error_category: the kind of failure, for a failure the UI explains, such as credentials that are not enough

Added with plain `add_column`, not a batch: on SQLite a batch rebuilds the table.

Revision ID: 8d2b6e4a1f93
Revises: 7c3f5a9e2d14
Create Date: 2026-12-14 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d2b6e4a1f93"
down_revision: str | Sequence[str] | None = "7c3f5a9e2d14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Jobs that failed before keep none: their error is the text it was.
    op.add_column("job", sa.Column("error_category", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("job", "error_category")
