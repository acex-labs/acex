from typing import ClassVar

from acex.observability.capability import TelemetryCapability
from acex.observability.components.base import TelemetryComponent

# Standard OIDs polled for every SNMP-capable node
_FIELDS = [
    {"oid": "1.3.6.1.2.1.1.3.0", "name": "uptime"},
    {"oid": "1.3.6.1.2.1.1.5.0", "name": "source", "is_tag": True},
]


class SnmpTelemetry(TelemetryComponent):
    kind: ClassVar[str] = "snmp"
    measurement: ClassVar[str] = "snmp"
    capability: ClassVar[TelemetryCapability | None] = TelemetryCapability.snmp

    def __init__(
        self,
        node_id: int,
        hostname: str,
        target_ip: str,
        site: str | None = None,
        region: str | None = None,
        availability_zone: str | None = None,
        community: str = "public",
    ):
        self.node_id = node_id
        self.hostname = hostname
        self.target_ip = target_ip
        self.site = site
        self.region = region
        self.availability_zone = availability_zone
        self.community = community

    def target_id(self) -> str:
        return f"node:{self.node_id}"

    def target_node(self) -> int | None:
        return self.node_id

    def tags(self) -> dict[str, str]:
        tags = {
            "node": self.hostname,
            "node_id": str(self.node_id),
        }
        if self.site:
            tags["site"] = self.site
        if self.region:
            tags["region"] = self.region
        if self.availability_zone:
            tags["availability_zone"] = self.availability_zone
        return tags

    def telegraf_input(self) -> dict | None:
        return {
            "plugin": "snmp",
            "config": {
                "agents": [f"udp://{self.target_ip}:161"],
                # The measurement is shared by every node, as for ping; the node is a tag. A measurement named after
                # the node would make a table for each node, which no dashboard can query as one.
                "name": self.measurement,
                "version": 2,
                "community": self.community,
            },
            "tags": self.tags(),
            "subtables": [{"name": "field", "data": field} for field in _FIELDS],
        }
