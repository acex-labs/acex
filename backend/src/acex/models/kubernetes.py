"""Kubernetes inventory and version tracking tables."""

from datetime import date, datetime

from acex.models.authorship import Authored
from sqlalchemy import JSON, BigInteger, Column, DateTime, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

_JSON = JSON().with_variant(JSONB(), "postgresql")


class KubernetesClusterBase(SQLModel):
    name: str = Field(unique=True, index=True)
    description: str | None = None
    site: str | None = None
    region: str | None = None
    agent_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("kubernetes_agent.id", ondelete="SET NULL"), nullable=True, index=True),
    )
    kubernetes_version: str | None = None
    platform: str | None = None
    credential_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("credential.id", ondelete="SET NULL"), nullable=True),
    )
    last_snapshot_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class KubernetesCluster(KubernetesClusterBase, Authored, table=True):
    __tablename__ = "kubernetes_cluster"

    id: int | None = Field(default=None, primary_key=True)


class KubernetesNode(SQLModel, table=True):
    __tablename__ = "kubernetes_node"
    __table_args__ = (UniqueConstraint("cluster_id", "name", name="uq_kubernetes_node_cluster_name"),)

    id: int | None = Field(default=None, primary_key=True)
    cluster_id: int = Field(
        sa_column=Column(Integer, ForeignKey("kubernetes_cluster.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    name: str
    roles: list[str] = Field(default_factory=list, sa_column=Column(_JSON, nullable=False))
    kubelet_version: str | None = None
    os_image: str | None = None
    kernel_version: str | None = None
    container_runtime: str | None = None
    architecture: str | None = None
    ready: bool = False
    cpu_capacity: str | None = None
    memory_capacity_bytes: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    labels: dict[str, str] = Field(default_factory=dict, sa_column=Column(_JSON, nullable=False))


class KubernetesWorkload(SQLModel, table=True):
    __tablename__ = "kubernetes_workload"
    __table_args__ = (
        UniqueConstraint("cluster_id", "namespace", "kind", "name", name="uq_kubernetes_workload_identity"),
    )

    id: int | None = Field(default=None, primary_key=True)
    cluster_id: int = Field(
        sa_column=Column(Integer, ForeignKey("kubernetes_cluster.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    namespace: str = Field(index=True)
    kind: str = Field(index=True)
    name: str = Field(index=True)
    replicas_desired: int | None = None
    replicas_ready: int | None = None
    labels: dict[str, str] = Field(default_factory=dict, sa_column=Column(_JSON, nullable=False))
    helm_chart: str | None = None
    helm_release: str | None = None


class KubernetesContainer(SQLModel, table=True):
    __tablename__ = "kubernetes_container"

    id: int | None = Field(default=None, primary_key=True)
    workload_id: int = Field(
        sa_column=Column(Integer, ForeignKey("kubernetes_workload.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    name: str
    image: str
    image_repository: str
    image_tag: str | None = None
    image_digest: str | None = None


class KubernetesAgentBase(SQLModel):
    name: str = Field(unique=True, index=True)
    description: str | None = None
    interval_seconds: int = 300
    enabled: bool = True
    config_revision: int = 0
    acked_revision: int = 0


class KubernetesAgent(KubernetesAgentBase, table=True):
    __tablename__ = "kubernetes_agent"

    id: int | None = Field(default=None, primary_key=True)
    #: API token credential the agent presents as its bearer token.
    token_credential_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("credential.id", ondelete="SET NULL"), nullable=True),
    )


class KubernetesAgentClusterLink(SQLModel, table=True):
    __tablename__ = "kubernetes_agent_cluster_link"

    agent_id: int = Field(
        sa_column=Column(Integer, ForeignKey("kubernetes_agent.id", ondelete="CASCADE"), primary_key=True)
    )
    cluster_id: int = Field(
        sa_column=Column(Integer, ForeignKey("kubernetes_cluster.id", ondelete="CASCADE"), primary_key=True)
    )


class KubernetesComponentBase(SQLModel):
    name: str = Field(unique=True, index=True)
    category: str = "app"
    match: dict[str, str | bool] = Field(default_factory=dict, sa_column=Column(_JSON, nullable=False))
    version_from: str = "image_tag"
    source_type: str = "none"
    source_ref: dict[str, str] = Field(default_factory=dict, sa_column=Column(_JSON, nullable=False))
    include_prereleases: bool = False


class KubernetesComponent(KubernetesComponentBase, Authored, table=True):
    __tablename__ = "kubernetes_component"

    id: int | None = Field(default=None, primary_key=True)


class KubernetesComponentPolicy(SQLModel, table=True):
    __tablename__ = "kubernetes_component_policy"

    id: int | None = Field(default=None, primary_key=True)
    component_id: int = Field(
        sa_column=Column(Integer, ForeignKey("kubernetes_component.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    cluster_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("kubernetes_cluster.id", ondelete="CASCADE"), nullable=True, index=True),
    )
    version: str
    golden: bool = False
    updated_by: str | None = None
    updated_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class KubernetesVersionCheck(SQLModel, table=True):
    __tablename__ = "kubernetes_version_check"

    component_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("kubernetes_component.id", ondelete="CASCADE"), primary_key=True, nullable=False
        )
    )
    latest_version: str | None = None
    latest_released_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    eol_date: date | None = None
    source_url: str | None = None
    checked_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    error: str | None = None


__all__ = [
    "KubernetesCluster",
    "KubernetesNode",
    "KubernetesWorkload",
    "KubernetesContainer",
    "KubernetesAgent",
    "KubernetesAgentClusterLink",
    "KubernetesComponent",
    "KubernetesComponentPolicy",
    "KubernetesVersionCheck",
]
