"""What ACEX knows of each node and writes to InfluxDB itself, for the dashboards and the metrics API to read beside
the telemetry: each change of its configuration with where it came from, its compliance, its inventory and its
exposure to CVEs.

A change is written when it is found, compliance whenever a node or the installation is measured, and the inventory
and the CVEs every hour, so that each node's latest value is never more than an hour old.
"""

import asyncio
import logging
from datetime import UTC, datetime

from acex.device_configs.device_config_manager import ConfigChange
from acex.metrics.writer import InfluxWriter, Line, NodeTags
from acex.models import StoredDeviceConfig
from acex_devkit.models.compliance import ConfigurationStatus, NodeCompliance
from acex_devkit.models.config_snapshot import ConfigChangeSource
from sqlalchemy import func
from sqlmodel import select

log = logging.getLogger(__name__)


class MetricsPublisher:
    #: How often the inventory and the CVEs are written.
    HOURLY = 3600
    #: How long after a start they are first written: the server answers its first requests first.
    FIRST = 60
    #: A value that differs between the assets of a cluster.
    MIXED = "mixed"

    def __init__(self, db_manager, writer: InfluxWriter, cves):
        self.db = db_manager
        self.writer = writer
        self.tags = NodeTags(db_manager)
        self.cves = cves
        self._task: asyncio.Task | None = None

    # ── changes of configuration ─────────────────────────────────────────────────────────────────────────────

    async def config_changed(self, change: ConfigChange) -> None:
        """A change of a node's configuration, as `config_change` with its `source`."""
        tags = self.tags.of([change.node_id]).get(change.node_id)
        if tags is None or not self.writer.enabled:
            return
        await self.writer.write([self.change_line(tags, change)])

    @staticmethod
    def change_line(tags: dict[str, str], change: ConfigChange) -> Line:
        summary = f"{change.source.value}: +{change.lines_added} -{change.lines_removed} lines"
        if change.actor:
            summary += f" by {change.actor}"
        if change.job_id:
            summary += f" (job {change.job_id})"
        return Line(
            "config_change",
            {**tags, "source": change.source.value},
            {
                "lines_changed": change.lines_added + change.lines_removed,
                "lines_added": change.lines_added,
                "lines_removed": change.lines_removed,
                "via_apply": int(change.source is ConfigChangeSource.apply),
                # Always written, so that a table of the changes has its columns before anyone applied anything.
                "actor": change.actor or "",
                "summary": summary,
                "job_id": change.job_id,
            },
            change.at,
        )

    # ── compliance ───────────────────────────────────────────────────────────────────────────────────────────

    async def compliance(self, results: dict[int, NodeCompliance]) -> None:
        """Each node's compliance as `compliance`: the counts ACEX's compliance pages sum, so that a percentage over
        any nodes is the same in both."""
        if not results or not self.writer.enabled:
            return
        tags = self.tags.of(results)
        now = datetime.now(UTC)
        await self.writer.write(
            self.compliance_line(tags[node_id], result, now) for node_id, result in results.items() if node_id in tags
        )

    def compliance_line(self, tags: dict[str, str], result: NodeCompliance, at: datetime) -> Line:
        configuration, software = result.configuration, result.software
        measured = configuration.status == ConfigurationStatus.measured
        assets = software.assets
        return Line(
            "compliance",
            {
                **tags,
                "source": "acex",
                "os_version": self.shared(a.os_version for a in assets),
                "hardware_model": self.shared(a.hardware_model for a in assets),
                "software_status": self.shared(a.status.value for a in assets),
            },
            {
                # A configuration not collected is counted by nobody, as on the compliance pages.
                "configuration_desired": configuration.total_desired if measured else None,
                "configuration_compliant": configuration.compliant_count if measured else None,
                "software_golden": software.golden_count,
                "software_accepted": software.accepted_count,
                "software_not_allowed": software.not_allowed_count,
                "software_no_policy": software.no_policy_count,
                "software_unknown_version": software.unknown_version_count,
            },
            at,
        )

    @classmethod
    def shared(cls, values) -> str | None:
        """The value the assets of a node agree on; for a cluster whose members differ, `mixed`."""
        found = {v for v in values if v}
        return found.pop() if len(found) == 1 else (cls.MIXED if found else None)

    # ── inventory and CVEs ───────────────────────────────────────────────────────────────────────────────────

    async def inventory(self) -> None:
        """Every node of the inventory, with how long ago its configuration was collected, as `inventory`, and its
        exposure to CVEs as `cve`. Beside the telemetry, the inventory shows what is not measured."""
        if not self.writer.enabled:
            return
        tags = self.tags.of()
        collected = self.collected_at()
        exposure = await asyncio.to_thread(self.cves.exposure) if self.cves is not None else {}
        now = datetime.now(UTC)
        lines = []
        for node_id, node_tags in tags.items():
            age = int((now - collected[node_id]).total_seconds()) if node_id in collected else None
            lines.append(
                Line("inventory", {**node_tags, "source": "acex"}, {"present": 1, "configuration_age": age}, now)
            )
            counts = exposure.get(node_id, {})
            lines.append(
                Line(
                    "cve",
                    {**node_tags, "source": "acex"},
                    {
                        "critical": counts.get("critical", 0),
                        "high": counts.get("high", 0),
                        "untriaged": counts.get("untriaged", 0),
                    },
                    now,
                )
            )
        await self.writer.write(lines)

    def collected_at(self) -> dict[int, datetime]:
        """When each node's configuration was last collected."""
        session = next(self.db.get_session())
        try:
            rows = session.exec(
                select(StoredDeviceConfig.node_instance_id, func.max(StoredDeviceConfig.last_collected_at)).group_by(
                    StoredDeviceConfig.node_instance_id
                )
            ).all()
        finally:
            session.close()
        found = {}
        for node_id, at in rows:
            if at is not None and str(node_id).isdigit():
                found[int(node_id)] = at if at.tzinfo else at.replace(tzinfo=UTC)
        return found

    # ── the hourly round ─────────────────────────────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self.writer.enabled and (self._task is None or self._task.done()):
            self._task = asyncio.get_running_loop().create_task(self._every_hour())

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

    async def _every_hour(self) -> None:
        await asyncio.sleep(self.FIRST)
        while True:
            try:
                await self.inventory()
            except Exception:
                log.exception("Could not write the inventory and the CVEs to InfluxDB")
            await asyncio.sleep(self.HOURLY)
