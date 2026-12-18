"""Kubernetes inventory and version tracking.

Revision ID: 2a7c9e4d1f6b
Revises: e5f7a9c1b3d2
Create Date: 2026-12-18 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "2a7c9e4d1f6b"
down_revision: str | Sequence[str] | None = ("e5f7a9c1b3d2", "8d2b6e4a1f93")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "kubernetes_agent",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("description", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("acked_revision", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_kubernetes_agent_name"), "kubernetes_agent", ["name"], unique=True)

    op.create_table(
        "kubernetes_cluster",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("description", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("site", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("region", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("agent_id", sa.Integer(), nullable=True),
        sa.Column("kubernetes_version", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("platform", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("last_snapshot_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("updated_by", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["agent_id"], ["kubernetes_agent.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_kubernetes_cluster_agent_id"), "kubernetes_cluster", ["agent_id"], unique=False)
    op.create_index(op.f("ix_kubernetes_cluster_name"), "kubernetes_cluster", ["name"], unique=True)

    op.create_table(
        "kubernetes_component",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("category", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("match", _JSON, nullable=False),
        sa.Column("version_from", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("source_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("source_ref", _JSON, nullable=False),
        sa.Column("include_prereleases", sa.Boolean(), nullable=False),
        sa.Column("created_by", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("updated_by", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_kubernetes_component_name"), "kubernetes_component", ["name"], unique=True)

    op.create_table(
        "kubernetes_agent_cluster_link",
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("cluster_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["agent_id"], ["kubernetes_agent.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["cluster_id"], ["kubernetes_cluster.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("agent_id", "cluster_id"),
    )
    op.create_table(
        "kubernetes_node",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cluster_id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("roles", _JSON, nullable=False),
        sa.Column("kubelet_version", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("os_image", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("kernel_version", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("container_runtime", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("architecture", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("ready", sa.Boolean(), nullable=False),
        sa.Column("cpu_capacity", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("memory_capacity_bytes", sa.BigInteger(), nullable=True),
        sa.Column("labels", _JSON, nullable=False),
        sa.ForeignKeyConstraint(["cluster_id"], ["kubernetes_cluster.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cluster_id", "name", name="uq_kubernetes_node_cluster_name"),
    )
    op.create_index(op.f("ix_kubernetes_node_cluster_id"), "kubernetes_node", ["cluster_id"], unique=False)

    op.create_table(
        "kubernetes_workload",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cluster_id", sa.Integer(), nullable=False),
        sa.Column("namespace", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("kind", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("replicas_desired", sa.Integer(), nullable=True),
        sa.Column("replicas_ready", sa.Integer(), nullable=True),
        sa.Column("labels", _JSON, nullable=False),
        sa.Column("helm_chart", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("helm_release", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(["cluster_id"], ["kubernetes_cluster.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cluster_id", "namespace", "kind", "name", name="uq_kubernetes_workload_identity"),
    )
    for column in ("cluster_id", "namespace", "kind", "name"):
        op.create_index(op.f(f"ix_kubernetes_workload_{column}"), "kubernetes_workload", [column], unique=False)

    op.create_table(
        "kubernetes_container",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workload_id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("image", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("image_repository", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("image_tag", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("image_digest", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(["workload_id"], ["kubernetes_workload.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_kubernetes_container_workload_id"), "kubernetes_container", ["workload_id"], unique=False)

    op.create_table(
        "kubernetes_component_policy",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("component_id", sa.Integer(), nullable=False),
        sa.Column("cluster_id", sa.Integer(), nullable=True),
        sa.Column("version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("golden", sa.Boolean(), nullable=False),
        sa.Column("updated_by", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["cluster_id"], ["kubernetes_cluster.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["component_id"], ["kubernetes_component.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("component_id", "cluster_id"):
        op.create_index(op.f(f"ix_kubernetes_component_policy_{column}"), "kubernetes_component_policy", [column])

    op.create_table(
        "kubernetes_version_check",
        sa.Column("component_id", sa.Integer(), nullable=False),
        sa.Column("latest_version", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("latest_released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("eol_date", sa.Date(), nullable=True),
        sa.Column("source_url", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(["component_id"], ["kubernetes_component.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("component_id"),
    )


def downgrade() -> None:
    op.drop_table("kubernetes_version_check")
    op.drop_index(op.f("ix_kubernetes_component_policy_cluster_id"), table_name="kubernetes_component_policy")
    op.drop_index(op.f("ix_kubernetes_component_policy_component_id"), table_name="kubernetes_component_policy")
    op.drop_table("kubernetes_component_policy")
    op.drop_index(op.f("ix_kubernetes_container_workload_id"), table_name="kubernetes_container")
    op.drop_table("kubernetes_container")
    for column in ("name", "kind", "namespace", "cluster_id"):
        op.drop_index(op.f(f"ix_kubernetes_workload_{column}"), table_name="kubernetes_workload")
    op.drop_table("kubernetes_workload")
    op.drop_index(op.f("ix_kubernetes_node_cluster_id"), table_name="kubernetes_node")
    op.drop_table("kubernetes_node")
    op.drop_table("kubernetes_agent_cluster_link")
    op.drop_index(op.f("ix_kubernetes_component_name"), table_name="kubernetes_component")
    op.drop_table("kubernetes_component")
    op.drop_index(op.f("ix_kubernetes_cluster_name"), table_name="kubernetes_cluster")
    op.drop_index(op.f("ix_kubernetes_cluster_agent_id"), table_name="kubernetes_cluster")
    op.drop_table("kubernetes_cluster")
    op.drop_index(op.f("ix_kubernetes_agent_name"), table_name="kubernetes_agent")
    op.drop_table("kubernetes_agent")
