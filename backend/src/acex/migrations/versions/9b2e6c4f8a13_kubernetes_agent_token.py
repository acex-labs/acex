"""Link each Kubernetes agent to the API token credential it authenticates with."""

import sqlalchemy as sa
from alembic import op

revision = "9b2e6c4f8a13"
down_revision = "4d31b6a2fe09"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("kubernetes_agent") as batch_op:
        batch_op.add_column(sa.Column("token_credential_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_kubernetes_agent_token_credential_id",
            "credential",
            ["token_credential_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("kubernetes_agent") as batch_op:
        batch_op.drop_constraint("fk_kubernetes_agent_token_credential_id", type_="foreignkey")
        batch_op.drop_column("token_credential_id")
