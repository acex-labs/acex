"""Link Kubernetes clusters to stored credentials."""

import sqlalchemy as sa
from alembic import op

revision = "4d31b6a2fe09"
down_revision = "2a7c9e4d1f6b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("kubernetes_cluster") as batch_op:
        batch_op.add_column(sa.Column("credential_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_kubernetes_cluster_credential_id", "credential", ["credential_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    with op.batch_alter_table("kubernetes_cluster") as batch_op:
        batch_op.drop_constraint("fk_kubernetes_cluster_credential_id", type_="foreignkey")
        batch_op.drop_column("credential_id")
