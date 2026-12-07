"""merge the heads of the audit calls, the CVE targets and the driver naming

Revision ID: e5f7a9c1b3d2
Revises: 58e0c4d21941, c4e8a2f6d1b9, d2a8e4c6f1b7
Create Date: 2026-12-07 17:00:00.000000

"""

from collections.abc import Sequence

revision: str = "e5f7a9c1b3d2"
down_revision: str | Sequence[str] | None = ("58e0c4d21941", "c4e8a2f6d1b9", "d2a8e4c6f1b7")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
