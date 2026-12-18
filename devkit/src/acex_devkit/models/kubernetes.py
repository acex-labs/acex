"""Kubernetes inventory, agent, component and version API models."""

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from acex_devkit.models.base import AuthoredResponse, PersistedResponse


class KubernetesNodeSnapshot(BaseModel):
    name: str
    roles: list[str] = Field(default_factory=list)
    kubelet_version: str | None = None
    os_image: str | None = None
    kernel_version: str | None = None
    container_runtime: str | None = None
    architecture: str | None = None
    ready: bool = False
    cpu_capacity: str | None = None
    memory_capacity_bytes: int | None = None
    labels: dict[str, str] = Field(default_factory=dict)


class KubernetesContainerSnapshot(BaseModel):
    name: str
    image: str


class KubernetesWorkloadSnapshot(BaseModel):
    namespace: str
    kind: Literal["Deployment", "StatefulSet", "DaemonSet", "CronJob"]
    name: str
    replicas_desired: int | None = None
    replicas_ready: int | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    helm_chart: str | None = None
    helm_release: str | None = None
    containers: list[KubernetesContainerSnapshot] = Field(default_factory=list)


class KubernetesSnapshot(BaseModel):
    kubernetes_version: str | None = None
    nodes: list[KubernetesNodeSnapshot] = Field(default_factory=list)
    workloads: list[KubernetesWorkloadSnapshot] = Field(default_factory=list)


class KubernetesClusterBase(BaseModel):
    name: str
    description: str | None = None
    site: str | None = None
    region: str | None = None
    agent_id: int | None = None
    platform: str | None = None
    credential_id: int | None = None


class KubernetesClusterCreate(KubernetesClusterBase):
    pass


class KubernetesClusterUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    site: str | None = None
    region: str | None = None
    agent_id: int | None = None
    credential_id: int | None = None


class KubernetesClusterResponse(PersistedResponse, KubernetesClusterBase):
    kubernetes_version: str | None = None
    platform: str | None = None
    last_snapshot_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None
    node_count: int = 0
    workload_count: int = 0


class KubernetesNodeResponse(PersistedResponse):
    cluster_id: int
    name: str
    roles: list[str] = Field(default_factory=list)
    kubelet_version: str | None = None
    os_image: str | None = None
    kernel_version: str | None = None
    container_runtime: str | None = None
    architecture: str | None = None
    ready: bool
    cpu_capacity: str | None = None
    memory_capacity_bytes: int | None = None
    labels: dict[str, str] = Field(default_factory=dict)


class KubernetesContainerResponse(PersistedResponse):
    workload_id: int
    name: str
    image: str
    image_repository: str
    image_tag: str | None = None
    image_digest: str | None = None


class KubernetesWorkloadResponse(PersistedResponse):
    cluster_id: int
    namespace: str
    kind: str
    name: str
    replicas_desired: int | None = None
    replicas_ready: int | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    helm_chart: str | None = None
    helm_release: str | None = None
    containers: list[KubernetesContainerResponse] = Field(default_factory=list)
    component_id: int | None = None
    component_name: str | None = None


class KubernetesAgentBase(BaseModel):
    name: str
    description: str | None = None
    interval_seconds: int = Field(default=300, ge=30, le=86400)
    enabled: bool = True
    cluster_ids: list[int] = Field(default_factory=list)
    token_credential_id: int | None = None


class KubernetesAgentCreate(KubernetesAgentBase):
    pass


class KubernetesAgentUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    interval_seconds: int | None = Field(default=None, ge=30, le=86400)
    enabled: bool | None = None
    cluster_ids: list[int] | None = None
    token_credential_id: int | None = None


class KubernetesAgentResponse(PersistedResponse, KubernetesAgentBase):
    config_revision: int = 0
    acked_revision: int = 0


class KubernetesAgentManifest(BaseModel):
    agent_id: int
    config_revision: int
    interval_seconds: int
    cluster_ids: list[int]


class KubernetesComponentCategory(StrEnum):
    app = "app"
    platform = "platform"


class KubernetesVersionSourceType(StrEnum):
    github_releases = "github_releases"
    endoflife = "endoflife"
    helm_index = "helm_index"
    none = "none"


class KubernetesVersionFrom(StrEnum):
    image_tag = "image_tag"
    helm_chart = "helm_chart"
    cluster_version = "cluster_version"


class KubernetesComponentBase(BaseModel):
    name: str
    category: KubernetesComponentCategory = KubernetesComponentCategory.app
    match: dict[str, str | bool] = Field(default_factory=dict)
    version_from: str = "image_tag"
    source_type: KubernetesVersionSourceType = KubernetesVersionSourceType.none
    source_ref: dict[str, str] = Field(default_factory=dict)
    include_prereleases: bool = False


class KubernetesComponentCreate(KubernetesComponentBase):
    from_workload_id: int | None = None


class KubernetesComponentUpdate(BaseModel):
    name: str | None = None
    category: KubernetesComponentCategory | None = None
    match: dict[str, str | bool] | None = None
    version_from: str | None = None
    source_type: KubernetesVersionSourceType | None = None
    source_ref: dict[str, str] | None = None
    include_prereleases: bool | None = None


class KubernetesComponentResponse(PersistedResponse, KubernetesComponentBase, AuthoredResponse):
    pass


class KubernetesComponentPolicyCreate(BaseModel):
    cluster_id: int | None = None
    version: str
    golden: bool = False


class KubernetesComponentPolicyUpdate(BaseModel):
    cluster_id: int | None = None
    version: str | None = None
    golden: bool | None = None


class KubernetesComponentPolicyResponse(PersistedResponse):
    component_id: int
    cluster_id: int | None = None
    version: str
    golden: bool
    updated_by: str | None = None
    updated_at: datetime | None = None


class KubernetesVersionStatus(StrEnum):
    unknown = "unknown"
    up_to_date = "up_to_date"
    behind = "behind"
    ahead = "ahead"
    mixed = "mixed"


class KubernetesVersionResponse(BaseModel):
    component_id: int
    component_name: str
    cluster_id: int
    cluster_name: str
    running_versions: list[str] = Field(default_factory=list)
    version_statuses: dict[str, KubernetesVersionStatus] = Field(default_factory=dict)
    latest_version: str | None = None
    golden_version: str | None = None
    target_version: str | None = None
    status: KubernetesVersionStatus
    eol_date: date | None = None
    checked_at: datetime | None = None
    source_url: str | None = None
    error: str | None = None


class KubernetesVersionCheckRequest(BaseModel):
    component_ids: list[int] | None = None


class KubernetesVersionCheckResult(BaseModel):
    checked: int
    failed: int


class KubernetesVersionCheckAccepted(BaseModel):
    accepted: bool


class KubernetesComponentSuggestion(BaseModel):
    name: str
    category: KubernetesComponentCategory
    match: dict[str, str | bool]
    version_from: str
    source_type: KubernetesVersionSourceType
    source_ref: dict[str, str] = Field(default_factory=dict)


__all__ = [
    "KubernetesNodeSnapshot",
    "KubernetesContainerSnapshot",
    "KubernetesWorkloadSnapshot",
    "KubernetesSnapshot",
    "KubernetesClusterCreate",
    "KubernetesClusterUpdate",
    "KubernetesClusterResponse",
    "KubernetesNodeResponse",
    "KubernetesWorkloadResponse",
    "KubernetesContainerResponse",
    "KubernetesAgentCreate",
    "KubernetesAgentUpdate",
    "KubernetesAgentResponse",
    "KubernetesAgentManifest",
    "KubernetesComponentCategory",
    "KubernetesVersionSourceType",
    "KubernetesVersionFrom",
    "KubernetesComponentCreate",
    "KubernetesComponentUpdate",
    "KubernetesComponentResponse",
    "KubernetesComponentPolicyCreate",
    "KubernetesComponentPolicyUpdate",
    "KubernetesComponentPolicyResponse",
    "KubernetesVersionStatus",
    "KubernetesVersionResponse",
    "KubernetesVersionCheckRequest",
    "KubernetesVersionCheckResult",
    "KubernetesVersionCheckAccepted",
    "KubernetesComponentSuggestion",
]
