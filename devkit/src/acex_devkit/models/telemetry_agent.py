from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from acex_devkit.models.base import AuthoredResponse, PersistedResponse
from acex_devkit.models.capability import TelemetryCapability


class InfluxDBVersion(StrEnum):
    v1 = "v1"
    v2 = "v2"
    v3 = "v3"


class SnmpVersion(StrEnum):
    v2c = "2c"
    v3 = "3"
    both = "both"


class SnmpSecLevel(StrEnum):
    no_auth_no_priv = "noAuthNoPriv"
    auth_no_priv = "authNoPriv"
    auth_priv = "authPriv"


class TelemetryAgentMatchRuleBase(BaseModel):
    region: str | None = None
    site: str | None = None
    vendor: str | None = None
    os: str | None = None
    admin_status: str | None = None
    provision_status: str | None = None
    role: str | None = None


class TelemetryAgentMatchRuleResponse(PersistedResponse, TelemetryAgentMatchRuleBase):
    pass


class TelemetryAgentMatchRuleCreate(TelemetryAgentMatchRuleBase):
    pass


class TelemetryAgentBase(BaseModel):
    name: str
    description: str | None = None
    snmp_version: SnmpVersion = SnmpVersion.v2c
    snmp_trap_port: int = 162
    syslog_port: int = 514
    snmpv3_sec_level: SnmpSecLevel | None = None
    # Inline security name — only used with noAuthNoPriv (no credential needed).
    # With authNoPriv/authPriv the username comes from the mapped credential.
    snmpv3_sec_name: str | None = None
    # References to Credentials holding trap receiver secrets.
    # snmpv2c_credential_id → credential of type "snmp_community" (field: community)
    # snmpv3_credential_id → credential of type "snmpv3" (fields: username/auth_*/priv_*)
    snmpv2c_credential_id: int | None = None
    snmpv3_credential_id: int | None = None


class TelemetryAgentCreate(TelemetryAgentBase):
    capabilities: list[TelemetryCapability] = []


class TelemetryAgentUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    capabilities: list[TelemetryCapability] | None = None
    snmp_version: SnmpVersion | None = None
    snmp_trap_port: int | None = None
    syslog_port: int | None = None
    snmpv3_sec_level: SnmpSecLevel | None = None
    snmpv3_sec_name: str | None = None
    snmpv2c_credential_id: int | None = None
    snmpv3_credential_id: int | None = None


class TelemetryAgentAck(BaseModel):
    config_revision: int
    # What the agent runs: its package version, the commit its image was built from and the branch that build
    # ran on (dev for development images). All optional, so an agent that does not report them still acks.
    agent_version: str | None = None
    build_id: str | None = None
    build_ref: str | None = None


class CapabilityCoverage(BaseModel):
    """Whether one node-scoped capability made it into the agent's config.

    For `skipped`, `reason` is a stable code (e.g. "no_management_ip",
    "no_logical_node", "component_error") and `detail` carries free-text
    context when available.
    """

    status: Literal["rendered", "skipped"]
    reason: str | None = None
    detail: str | None = None


class NodeCoverage(BaseModel):
    """One node the agent covers, and which capabilities are rendered for it.

    `capabilities` holds only granted, node-scoped capabilities (e.g. icmp,
    snmp) — agent-level listeners such as snmp_trap/syslog are not per node.
    """

    node_id: int
    hostname: str | None = None
    source: Literal["explicit", "rule", "both"]
    capabilities: dict[TelemetryCapability, CapabilityCoverage] = {}


class TelemetryAgentResponse(PersistedResponse, TelemetryAgentBase, AuthoredResponse):
    config_revision: int = 0
    last_config_poll: str | None = None
    acked_revision: int = 0
    acked_at: str | None = None
    # Reported by the agent in its last ack; None until it has sent them.
    agent_version: str | None = None
    build_id: str | None = None
    build_ref: str | None = None
    capabilities: list[TelemetryCapability] = []
    nodes: list[int] = []
    rules: list[TelemetryAgentMatchRuleResponse] = []
    resolved_nodes: list[int] = []
    # Only populated on single-agent reads (GET /agents/{id}); empty in listings.
    node_coverage: list[NodeCoverage] = []


__all__ = [
    "InfluxDBVersion",
    "SnmpSecLevel",
    "SnmpVersion",
    "TelemetryAgentAck",
    "TelemetryAgentBase",
    "TelemetryAgentCreate",
    "TelemetryAgentMatchRuleBase",
    "TelemetryAgentMatchRuleCreate",
    "TelemetryAgentMatchRuleResponse",
    "TelemetryAgentResponse",
    "TelemetryAgentUpdate",
    "CapabilityCoverage",
    "NodeCoverage",
]
