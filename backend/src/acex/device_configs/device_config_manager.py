import base64
import difflib
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from acex.models import DeviceConfig, DeviceConfigResponse, StoredDeviceConfig
from acex.models.job import Job
from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex.plugins.neds.manager import NEDManager
from acex.utils.collection_state import record_success
from acex_devkit.models.config_snapshot import ConfigChangeSource, ConfigReadReason
from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import select

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConfigChange:
    """A node's configuration changed: where the change came from, and how many lines it added and removed."""

    node_id: int
    source: ConfigChangeSource
    at: datetime
    lines_added: int
    lines_removed: int
    job_id: int | None = None
    actor: str | None = None


class ConfigOutput(StrEnum):
    PARSED = "parsed"
    RENDERED = "rendered"


class DeviceConfigManager:
    """
    This class manages input and retreival of
    device configurations.
    """

    def __init__(self, db_manager, inventory=None):
        self.db = db_manager
        self.inventory = inventory
        self.neds = NEDManager()
        #: Called with each change of a node's configuration once it is stored, the first one excepted.
        self.on_changed: list[Callable[[ConfigChange], Awaitable[None]]] = []

    async def _get_ned(self, node_instance):
        # Hitta asset baserat på node instance id.
        return self.neds.get_driver_instance(node_instance.asset.ned_id)

    def list_config_hashes(
        self,
        node_instance_id: str,
        point_in_time: datetime = None,
        limit: int = 100,
    ) -> list:

        session = next(self.db.get_session())
        try:
            # Bygg upp query med specifika kolumner (exkluderar content)
            statement = select(
                StoredDeviceConfig.id,
                StoredDeviceConfig.hash,
                StoredDeviceConfig.created_at,
                StoredDeviceConfig.last_collected_at,
                StoredDeviceConfig.node_instance_id,
                StoredDeviceConfig.source,
                StoredDeviceConfig.job_id,
                StoredDeviceConfig.actor,
            ).where(StoredDeviceConfig.node_instance_id == node_instance_id)

            if point_in_time is not None:
                statement = statement.where(StoredDeviceConfig.created_at <= point_in_time)

            results = session.exec(statement.order_by(StoredDeviceConfig.created_at.desc()).limit(limit)).all()

            return [
                {
                    "id": result.id,
                    "hash": result.hash,
                    "created_at": result.created_at,
                    "last_collected_at": result.last_collected_at,
                    "node_instance_id": result.node_instance_id,
                    "source": result.source,
                    "job_id": result.job_id,
                    "actor": result.actor,
                }
                for result in results
            ]
        finally:
            session.close()

    def list_changes(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
        site: str | None = None,
        role: str | None = None,
        hostname: str | None = None,
        sort_by: str = "created_at",
        sort_order: str = "desc",
        limit: int = 500,
    ) -> list:
        """
        Return config snapshots across all node instances within the
        optional [since, until] window, each enriched with the previous
        snapshot for the same node (computed over the full history, not
        just the window) so the caller can diff `previous_hash → hash`
        directly. Each says where the change came from (`source`: apply,
        shadow or initial) and, for one applied by a job, the job and who
        ordered it (`job_id`, `actor`).

        Filters (`site`, `role`, `hostname`) match against the corresponding
        LogicalNode fields as case-insensitive substring matches.
        `sort_by` accepts `created_at | hostname | site | role`; `sort_order`
        is `asc | desc`. Time-based sort runs in SQL; node-attribute sort
        runs in Python over the limited result.
        """
        until_value = until or datetime.now(UTC)
        sort_order_norm = "asc" if str(sort_order).lower() == "asc" else "desc"

        session = next(self.db.get_session())
        try:
            # Pre-resolve matching node ids if any node-attribute filter is set
            matching_ids: list[str] | None = None
            if site or role or hostname:
                q = select(Node.id).join(
                    LogicalNode,
                    LogicalNode.id == Node.logical_node_id,
                )
                if site:
                    q = q.where(LogicalNode.site.ilike(f"%{site}%"))
                if role:
                    q = q.where(LogicalNode.role.ilike(f"%{role}%"))
                if hostname:
                    q = q.where(LogicalNode.hostname.ilike(f"%{hostname}%"))
                matching_ids = [str(node_id) for node_id in session.exec(q).all()]
                if not matching_ids:
                    return []

            prev_hash = (
                func.lag(StoredDeviceConfig.hash)
                .over(
                    partition_by=StoredDeviceConfig.node_instance_id,
                    order_by=StoredDeviceConfig.created_at,
                )
                .label("previous_hash")
            )
            prev_created = (
                func.lag(StoredDeviceConfig.created_at)
                .over(
                    partition_by=StoredDeviceConfig.node_instance_id,
                    order_by=StoredDeviceConfig.created_at,
                )
                .label("previous_created_at")
            )

            sub = (
                select(
                    StoredDeviceConfig.id,
                    StoredDeviceConfig.hash,
                    StoredDeviceConfig.created_at,
                    StoredDeviceConfig.node_instance_id,
                    StoredDeviceConfig.source,
                    StoredDeviceConfig.job_id,
                    StoredDeviceConfig.actor,
                    prev_hash,
                    prev_created,
                )
                .where(
                    StoredDeviceConfig.created_at <= until_value,
                )
                .subquery()
            )

            # Every column of the subquery, so rows keep their named fields.
            outer = select(*sub.c)
            if since is not None:
                outer = outer.where(sub.c.created_at >= since)
            if matching_ids is not None:
                outer = outer.where(sub.c.node_instance_id.in_(matching_ids))

            time_order = sub.c.created_at.asc() if sort_order_norm == "asc" else sub.c.created_at.desc()
            outer = outer.order_by(time_order)
            rows = session.exec(outer.limit(limit)).all()

            # Batch-resolve hostname/site/role per node_instance_id
            node_id_strs = list({r.node_instance_id for r in rows})
            int_ids = []
            for nid in node_id_strs:
                try:
                    int_ids.append(int(nid))
                except (TypeError, ValueError):
                    pass

            meta_map: dict[str, dict] = {}
            if int_ids:
                nodes = session.exec(select(Node).where(Node.id.in_(int_ids))).all()
                ln_ids = [n.logical_node_id for n in nodes]
                logical_nodes = (
                    session.exec(select(LogicalNode).where(LogicalNode.id.in_(ln_ids))).all() if ln_ids else []
                )
                ln_map = {ln.id: ln for ln in logical_nodes}
                for n in nodes:
                    ln = ln_map.get(n.logical_node_id)
                    meta_map[str(n.id)] = {
                        "hostname": ln.hostname if ln else None,
                        "site": ln.site if ln else None,
                        "role": ln.role if ln else None,
                    }

            result = [
                {
                    "id": r.id,
                    "node_instance_id": r.node_instance_id,
                    "hostname": (meta_map.get(r.node_instance_id) or {}).get("hostname"),
                    "site": (meta_map.get(r.node_instance_id) or {}).get("site"),
                    "role": (meta_map.get(r.node_instance_id) or {}).get("role"),
                    "hash": r.hash,
                    "created_at": r.created_at,
                    "previous_hash": r.previous_hash,
                    "previous_created_at": r.previous_created_at,
                    "source": r.source,
                    "job_id": r.job_id,
                    "actor": r.actor,
                }
                for r in rows
            ]

            if sort_by in ("hostname", "site", "role"):
                reverse = sort_order_norm == "desc"
                # Stable sort: items with same key keep DB order (created_at)
                result.sort(key=lambda x: (x.get(sort_by) or "").lower(), reverse=reverse)

            return result
        finally:
            session.close()

    def config_id_by_hash(self, node_instance_id: str, config_hash: str) -> int | None:
        """The newest stored configuration of the node with this hash, if there is one."""
        session = next(self.db.get_session())
        try:
            return session.exec(
                select(StoredDeviceConfig.id)
                .where(StoredDeviceConfig.node_instance_id == node_instance_id, StoredDeviceConfig.hash == config_hash)
                .order_by(StoredDeviceConfig.created_at.desc())
                .limit(1)
            ).first()
        finally:
            session.close()

    def get_config_by_id(self, node_instance_id: str, config_id: int) -> StoredDeviceConfig:

        session = next(self.db.get_session())
        try:
            existing = session.exec(
                select(StoredDeviceConfig).where(
                    StoredDeviceConfig.id == config_id,
                    StoredDeviceConfig.node_instance_id == node_instance_id,
                )
            ).first()
            return existing
        finally:
            session.close()

    async def get_latest_config(
        self, node_instance_id: str, output: ConfigOutput = ConfigOutput.RENDERED
    ) -> DeviceConfigResponse:

        session = next(self.db.get_session())
        try:
            existing = session.exec(
                select(StoredDeviceConfig)
                .where(StoredDeviceConfig.node_instance_id == node_instance_id)
                .order_by(StoredDeviceConfig.created_at.desc())
                # first() takes one row but does not ask for one: without the limit every stored version of the
                # node, content and all, is fetched first.
                .limit(1)
            ).first()

            if output == ConfigOutput.PARSED:
                if existing is None:
                    return existing
                # Get ned from node_instance.asset
                node_instance = await self.inventory.node_instances.get(node_instance_id)
                ned = await self._get_ned(node_instance)

                if ned is None:
                    existing.content = ""
                    return existing
                parsed = ned.parse(existing.content, node_instance)
                return DeviceConfigResponse(
                    node_instance_id=existing.node_instance_id,
                    content=parsed.configuration,
                    hash=existing.hash,
                    created_at=existing.created_at,
                    metadata=parsed.metadata,
                )
            else:
                return existing
        finally:
            session.close()

    def diff_configs(
        self,
        node_instance_id: str,
        a: int,
        b: int,
    ) -> dict:
        """Return a structured line-by-line diff between two stored configs.

        Query params `a` and `b` are config snapshot ids. The response is a dict with:
          - config_a / config_b: hash + created_at metadata
          - diff: list of {type, line_a?, line_b?, text} — same shape the
                  frontend previously computed locally with computeDiff()
          - stats: {added, removed, equal} counts
        """
        session = next(self.db.get_session())
        try:
            cfg_a = session.exec(
                select(StoredDeviceConfig).where(
                    StoredDeviceConfig.id == a, StoredDeviceConfig.node_instance_id == node_instance_id
                )
            ).first()
            cfg_b = session.exec(
                select(StoredDeviceConfig).where(
                    StoredDeviceConfig.id == b, StoredDeviceConfig.node_instance_id == node_instance_id
                )
            ).first()

            if not cfg_a:
                raise HTTPException(status_code=404, detail=f"Config not found: {a}")
            if not cfg_b:
                raise HTTPException(status_code=404, detail=f"Config not found: {b}")

            lines_a = (cfg_a.content or "").splitlines()
            lines_b = (cfg_b.content or "").splitlines()

            matcher = difflib.SequenceMatcher(None, lines_a, lines_b, autojunk=False)
            diff = []

            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == "equal":
                    for k in range(i2 - i1):
                        diff.append(
                            {"type": "equal", "line_a": i1 + k + 1, "line_b": j1 + k + 1, "text": lines_a[i1 + k]}
                        )
                elif tag in ("replace", "delete"):
                    for k in range(i2 - i1):
                        diff.append({"type": "remove", "line_a": i1 + k + 1, "text": lines_a[i1 + k]})
                    if tag == "replace":
                        for k in range(j2 - j1):
                            diff.append({"type": "add", "line_b": j1 + k + 1, "text": lines_b[j1 + k]})
                elif tag == "insert":
                    for k in range(j2 - j1):
                        diff.append({"type": "add", "line_b": j1 + k + 1, "text": lines_b[j1 + k]})

            added = sum(1 for d in diff if d["type"] == "add")
            removed = sum(1 for d in diff if d["type"] == "remove")
            equal = sum(1 for d in diff if d["type"] == "equal")

            return {
                "config_a": {
                    "hash": cfg_a.hash,
                    "created_at": cfg_a.created_at.isoformat() if cfg_a.created_at else None,
                },
                "config_b": {
                    "hash": cfg_b.hash,
                    "created_at": cfg_b.created_at.isoformat() if cfg_b.created_at else None,
                },
                "diff": diff,
                "stats": {"added": added, "removed": removed, "equal": equal},
            }
        finally:
            session.close()

    async def upload_config(
        self,
        payload: DeviceConfig,
    ) -> StoredDeviceConfig:
        # Normalize: strip non-intent data and mask secrets via NED
        node_instance = await self.inventory.node_instances.get(payload.node_instance_id)
        ned = await self._get_ned(node_instance)

        raw = base64.b64decode(payload.content).decode("utf-8")

        if ned is not None:
            cleaned = ned.normalize(raw)
            cleaned = ned.mask(cleaned)
        else:
            cleaned = raw

        content = cleaned
        config_hash = hashlib.md5(content.encode("utf-8")).hexdigest()

        # spara till db med hash
        session = next(self.db.get_session())
        try:
            # Skippa om senaste configen har samma hash (ingen faktisk ändring)
            latest = session.exec(
                select(StoredDeviceConfig)
                .where(StoredDeviceConfig.node_instance_id == payload.node_instance_id)
                .order_by(StoredDeviceConfig.created_at.desc())
                # first() takes one row but does not ask for one: without the limit every stored version of the
                # node, content and all, is fetched first.
                .limit(1)
            ).first()

            now = datetime.now(UTC)
            if latest and latest.hash == config_hash:
                # The device was polled and nothing changed, so only the time it was last seen moves
                last_change = str(latest.created_at)
                latest.last_collected_at = now
                session.add(latest)
                record_success(session, int(payload.node_instance_id), now)
                session.commit()
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "Config not changed since last time",
                        "last_hash": config_hash,
                        "last_change": last_change,
                        "node_instance_id": payload.node_instance_id,
                    },
                )

            source, actor = self.source_of(session, latest, payload)
            save_this = StoredDeviceConfig(
                node_instance_id=payload.node_instance_id,
                hash=config_hash,
                content=content,
                created_at=now,
                last_collected_at=now,
                source=source.value,
                job_id=payload.job_id if source is ConfigChangeSource.apply else None,
                actor=actor,
            )

            session.add(save_this)
            record_success(session, int(payload.node_instance_id), now)
            session.commit()
            session.refresh(save_this)
            previous = latest.content if latest else None
        finally:
            session.close()
        if previous is not None:
            await self.changed(self.change_of(save_this, previous))
        return save_this

    @staticmethod
    def source_of(
        session, latest: StoredDeviceConfig | None, payload: DeviceConfig
    ) -> tuple[ConfigChangeSource, str | None]:
        """Where a change came from: the patch of the job that read it after applying, or anything else. A node's
        first configuration changed nothing."""
        if latest is None:
            return ConfigChangeSource.initial, None
        if payload.reason == ConfigReadReason.after_apply and payload.job_id is not None:
            job = session.get(Job, payload.job_id)
            return ConfigChangeSource.apply, job.created_by if job else None
        return ConfigChangeSource.shadow, None

    @staticmethod
    def change_of(stored: StoredDeviceConfig, previous: str) -> ConfigChange:
        added = removed = 0
        for line in difflib.unified_diff(previous.splitlines(), stored.content.splitlines(), lineterm="", n=0):
            if line.startswith("+") and not line.startswith("+++"):
                added += 1
            elif line.startswith("-") and not line.startswith("---"):
                removed += 1
        return ConfigChange(
            node_id=int(stored.node_instance_id),
            source=ConfigChangeSource(stored.source),
            at=stored.created_at,
            lines_added=added,
            lines_removed=removed,
            job_id=stored.job_id,
            actor=stored.actor,
        )

    async def changed(self, change: ConfigChange) -> None:
        """Tells each listener of a change; one that fails does not fail the upload."""
        for listener in self.on_changed:
            try:
                await listener(change)
            except Exception:
                log.exception(f"A listener of configuration changes failed for node {change.node_id}")
