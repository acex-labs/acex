from acex.observability.agents.models import (
    TelemetryAgent,
    TelemetryAgentCapabilityLink,
    TelemetryAgentMatchRule,
    TelemetryAgentNodeLink,
)
from acex_devkit.models import AttributeValue, ExternalValue

from .asset import Asset, AssetCluster, AssetClusterLink, AssetResponse, AssetUpdate, Ned
from .collection_agent import CollectionAgent, CollectionAgentMatchRule, CollectionAgentNodeLink
from .collection_state import NodeCollectionState
from .contacts import Contact, ContactAssignment, ContactResponse
from .credential import Credential, CredentialField, NodeCredential, SiteCredential
from .device_config import DeviceConfig, DeviceConfigResponse, StoredDeviceConfig
from .lldp_neighbor import LldpNeighbor
from .logical_node import LogicalNode, LogicalNodeConfigResponse, LogicalNodeListResponse, LogicalNodeResponse
from .kubernetes import (
    KubernetesAgent,
    KubernetesAgentClusterLink,
    KubernetesCluster,
    KubernetesComponent,
    KubernetesComponentPolicy,
    KubernetesContainer,
    KubernetesNode,
    KubernetesVersionCheck,
    KubernetesWorkload,
)
from .management_connections import ManagementConnection, ManagementConnectionBase, ManagementConnectionResponse
from .node import Node, NodeAdminStatus, NodeInstance, NodeListResponse, NodeProvisionStatus
from .oper_snapshot import OperSnapshotRow
from .pagination import PaginatedResponse
from .regions import AvailabilityZone, Region, RegionResponse
from .sites import Site, SiteResponse

system_models = [
    Asset,
    Ned,
    LogicalNode,
    Node,
    Site,
    Contact,
    ContactAssignment,
    Region,
    AvailabilityZone,
    TelemetryAgent,
    TelemetryAgentNodeLink,
    TelemetryAgentCapabilityLink,
    TelemetryAgentMatchRule,
    CollectionAgent,
    CollectionAgentNodeLink,
    CollectionAgentMatchRule,
    KubernetesCluster,
    KubernetesNode,
    KubernetesWorkload,
    KubernetesContainer,
    KubernetesAgent,
    KubernetesAgentClusterLink,
    KubernetesComponent,
    KubernetesComponentPolicy,
    KubernetesVersionCheck,
    LldpNeighbor,
    OperSnapshotRow,
    Credential,
    CredentialField,
    NodeCredential,
    SiteCredential,
]

__all__ = [
    "TelemetryAgent",
    "TelemetryAgentCapabilityLink",
    "TelemetryAgentMatchRule",
    "TelemetryAgentNodeLink",
    "AttributeValue",
    "ExternalValue",
    "Asset",
    "AssetCluster",
    "AssetClusterLink",
    "AssetResponse",
    "AssetUpdate",
    "Ned",
    "CollectionAgent",
    "CollectionAgentMatchRule",
    "CollectionAgentNodeLink",
    "KubernetesCluster",
    "KubernetesNode",
    "KubernetesWorkload",
    "KubernetesContainer",
    "KubernetesAgent",
    "KubernetesAgentClusterLink",
    "KubernetesComponent",
    "KubernetesComponentPolicy",
    "KubernetesVersionCheck",
    "NodeCollectionState",
    "Contact",
    "ContactAssignment",
    "ContactResponse",
    "Credential",
    "CredentialField",
    "NodeCredential",
    "SiteCredential",
    "DeviceConfig",
    "DeviceConfigResponse",
    "StoredDeviceConfig",
    "LldpNeighbor",
    "OperSnapshotRow",
    "LogicalNode",
    "LogicalNodeConfigResponse",
    "LogicalNodeListResponse",
    "LogicalNodeResponse",
    "ManagementConnection",
    "ManagementConnectionBase",
    "ManagementConnectionResponse",
    "Node",
    "NodeListResponse",
    "NodeInstance",
    "NodeAdminStatus",
    "NodeProvisionStatus",
    "PaginatedResponse",
    "Region",
    "RegionResponse",
    "AvailabilityZone",
    "Site",
    "SiteResponse",
    "system_models",
]
