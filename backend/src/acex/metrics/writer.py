"""What ACEX itself writes to InfluxDB beside the telemetry agents: line protocol to its primary InfluxDB 3, each node's
values tagged as the agents tag them, so that a node is the same series whoever wrote it."""

import logging
from collections.abc import Iterable
from datetime import UTC, datetime

import httpx
from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex.observability.components.base import NodeTarget
from acex.placements import NOWHERE, Placements
from acex.settings.influxdb import InfluxDBSettings
from acex_devkit.models.telemetry_agent import InfluxDBVersion
from sqlmodel import select

log = logging.getLogger(__name__)


class Line:
    """One point in line protocol. A tag or field without a value is left out."""

    def __init__(self, measurement: str, tags: dict[str, str], fields: dict, time: datetime | None = None):
        self.measurement = measurement
        self.tags = {k: v for k, v in tags.items() if v not in (None, "")}
        self.fields = {k: v for k, v in fields.items() if v is not None}
        self.time = time or datetime.now(UTC)

    def __str__(self) -> str:
        tags = "".join(f",{self.key(k)}={self.key(str(v))}" for k, v in sorted(self.tags.items()))
        fields = ",".join(f"{self.key(k)}={self.value(v)}" for k, v in self.fields.items())
        return f"{self.key(self.measurement)}{tags} {fields} {int(self.time.timestamp())}"

    @property
    def writable(self) -> bool:
        return bool(self.fields)

    @staticmethod
    def key(text: str) -> str:
        return text.replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")

    @staticmethod
    def value(value) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int):
            return f"{value}i"
        if isinstance(value, float):
            return repr(value)
        return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


class InfluxWriter:
    """Writes to the primary InfluxDB output when it is an InfluxDB 3; without one it writes nothing. A failed write
    is logged and dropped: what ACEX writes is written again, and must never hold up what wrote it."""

    TIMEOUT = 10.0

    def __init__(self, settings: InfluxDBSettings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        #: What carries the requests; a test gives one that answers itself.
        self.transport = transport

    @property
    def enabled(self) -> bool:
        output = self.settings.primary_output
        return output is not None and output.version == InfluxDBVersion.v3

    async def write(self, lines: Iterable[Line]) -> bool:
        body = "\n".join(str(line) for line in lines if line.writable)
        if not body or not self.enabled:
            return False
        output = self.settings.primary_output
        headers = {"Content-Type": "text/plain; charset=utf-8"}
        if output.token:
            headers["Authorization"] = f"Bearer {output.token}"
        try:
            async with httpx.AsyncClient(timeout=self.TIMEOUT, transport=self.transport) as client:
                response = await client.post(
                    f"{output.url.rstrip('/')}/api/v3/write_lp",
                    params={"db": output.database, "precision": "second"},
                    content=body.encode(),
                    headers=headers,
                )
            if response.status_code >= 300:
                log.warning(
                    f"InfluxDB refused {body.count(chr(10)) + 1} line(s): {response.status_code} {response.text[:200]}"
                )
                return False
        except httpx.HTTPError as e:
            log.warning(f"Could not write to InfluxDB: {e}")
            return False
        return True


class NodeTags:
    """The tags of each node's values, the same as the telemetry agents write: node, node_id, site, region,
    availability zone and role, where the node has them."""

    def __init__(self, db_manager):
        self.db = db_manager

    def of(self, node_ids: Iterable[int] | None = None) -> dict[int, dict[str, str]]:
        statement = select(Node.id, LogicalNode).join(LogicalNode, Node.logical_node_id == LogicalNode.id)
        if node_ids is not None:
            statement = statement.where(Node.id.in_(list(node_ids)))
        session = next(self.db.get_session())
        try:
            rows = session.exec(statement).all()
        finally:
            session.close()
        placements = Placements(self.db).of(ln.site for _, ln in rows if ln.site)
        tags = {}
        for node_id, ln in rows:
            placement = placements.get(ln.site, NOWHERE)
            target = NodeTarget(
                node_id=node_id,
                hostname=ln.hostname,
                target_ip="",
                site=ln.site,
                region=placement.region,
                availability_zone=placement.availability_zone,
                role=ln.role,
            )
            tags[node_id] = target.tags()
        return tags
