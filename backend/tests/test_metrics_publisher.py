"""What ACEX writes to InfluxDB itself: each change of configuration with where it came from, compliance, the
inventory and the CVEs, tagged as the telemetry agents tag a node."""

import asyncio
import base64
from datetime import UTC, datetime, timedelta

import acex.inventory.inventory  # noqa: F401  — registers all SQLModel tables
import httpx
import pytest
from acex.device_configs.device_config_manager import ConfigChange, DeviceConfigManager
from acex.metrics.publisher import MetricsPublisher
from acex.metrics.writer import InfluxWriter, Line, NodeTags
from acex.models import DeviceConfig, StoredDeviceConfig
from acex.models.job import Job
from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex.observability.components.base import NodeTarget
from acex.settings.influxdb import InfluxDBSettings
from acex_devkit.models.compliance import (
    AssetSoftwareCompliance,
    ConfigurationCompliance,
    ConfigurationStatus,
    NodeCompliance,
    SoftwareCompliance,
    SoftwareStatus,
)
from acex_devkit.models.config_snapshot import ConfigChangeSource, ConfigReadReason
from acex_devkit.models.platform import OS
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

NOW = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
INFLUXDB = InfluxDBSettings(url="http://influx:8181", database="acex", token="t")


class Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session

    def add_node(self, hostname: str = "sto-core-01", site: str | None = "sto", role: str = "core") -> int:
        with Session(self.engine) as session:
            ln = LogicalNode(hostname=hostname, site=site, role=role)
            session.add(ln)
            session.flush()
            node = Node(asset_ref_id=ln.id, logical_node_id=ln.id)
            session.add(node)
            session.commit()
            return node.id

    def add_job(self, created_by: str) -> int:
        with Session(self.engine) as session:
            job = Job(type="acex.operations.patch.apply", created_by=created_by, created_at=NOW)
            session.add(job)
            session.commit()
            return job.id


class Recorder:
    """An InfluxDB that keeps the lines written to it."""

    def __init__(self):
        self.bodies: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v3/write_lp" and request.url.params["db"] == "acex"
        assert request.headers["Authorization"] == "Bearer t"
        self.bodies.append(request.content.decode())
        return httpx.Response(204)

    @property
    def lines(self) -> list[str]:
        return [line for body in self.bodies for line in body.splitlines()]


class Failing:
    """A listener whose InfluxDB is down."""

    async def __call__(self, change):
        raise RuntimeError("down")


class Cves:
    def __init__(self, exposure):
        self.found = exposure

    def exposure(self):
        return self.found


def manager(db: Db) -> DeviceConfigManager:
    async def get_node(node_instance_id):
        return type("Node", (), {"asset": type("Asset", (), {"ned_id": None})()})()

    async def no_ned(node_instance):
        return None

    found = DeviceConfigManager(
        db, inventory=type("Inventory", (), {"node_instances": type("N", (), {"get": staticmethod(get_node)})()})()
    )
    found._get_ned = no_ned
    return found


def upload(dcm, node_id: int, text: str, reason=ConfigReadReason.collection, job_id=None):
    content = base64.b64encode(text.encode()).decode()
    payload = DeviceConfig(node_instance_id=str(node_id), content=content, reason=reason, job_id=job_id)
    return asyncio.run(dcm.upload_config(payload))


def publisher(db: Db, recorder: Recorder, cves=None) -> MetricsPublisher:
    return MetricsPublisher(db, InfluxWriter(INFLUXDB, httpx.MockTransport(recorder)), cves)


# ── where a change came from ─────────────────────────────────────────────────────────────────────────────────


def test_a_change_read_after_an_apply_is_the_apply_and_any_other_is_shadow():
    db = Db()
    node, job = db.add_node(), db.add_job("anna")
    dcm, changes = manager(db), []
    dcm.on_changed.append(lambda change: asyncio.sleep(0, changes.append(change)))

    first = upload(dcm, node, "hostname a\n")
    by_hand = upload(dcm, node, "hostname a\nlogging host 10.0.0.1\n")
    before = upload(dcm, node, "hostname b\nlogging host 10.0.0.1\n", ConfigReadReason.before_apply, job)
    applied = upload(dcm, node, "hostname b\nntp server 10.0.0.2\n", ConfigReadReason.after_apply, job)

    assert [first.source, by_hand.source, before.source, applied.source] == ["initial", "shadow", "shadow", "apply"]
    assert (applied.job_id, applied.actor) == (job, "anna")
    assert (before.job_id, before.actor) == (None, None)  # found by the apply, not made by it
    # The first configuration changed nothing; each change says how many lines it added and removed.
    assert [(c.source, c.lines_added, c.lines_removed) for c in changes] == [
        (ConfigChangeSource.shadow, 1, 0),
        (ConfigChangeSource.shadow, 1, 1),
        (ConfigChangeSource.apply, 1, 1),
    ]


def test_an_unchanged_configuration_is_no_change():
    db = Db()
    node = db.add_node()
    dcm, changes = manager(db), []
    dcm.on_changed.append(lambda change: asyncio.sleep(0, changes.append(change)))
    upload(dcm, node, "hostname a\n")

    with pytest.raises(HTTPException):
        upload(dcm, node, "hostname a\n", ConfigReadReason.after_apply, db.add_job("anna"))

    assert changes == []


def test_a_failing_listener_does_not_fail_the_upload():
    db = Db()
    node = db.add_node()
    dcm = manager(db)
    dcm.on_changed.append(Failing())
    upload(dcm, node, "hostname a\n")

    assert upload(dcm, node, "hostname b\n").source == "shadow"


# ── line protocol and the writer ─────────────────────────────────────────────────────────────────────────────


def test_a_line_escapes_what_line_protocol_needs_and_leaves_out_what_has_no_value():
    line = Line(
        "config_change", {"node": "a b,c", "site": None, "source": "apply"}, {"n": 3, "x": None, "s": 'say "hi"'}, NOW
    )

    assert str(line) == f'config_change,node=a\\ b\\,c,source=apply n=3i,s="say \\"hi\\"" {int(NOW.timestamp())}'
    assert not Line("m", {}, {"x": None}).writable


def test_nothing_is_written_without_an_influxdb_3():
    recorder = Recorder()
    for settings in (InfluxDBSettings(), InfluxDBSettings(url="http://i:8086", version="v2")):
        writer = InfluxWriter(settings, httpx.MockTransport(recorder))
        assert not writer.enabled
        assert asyncio.run(writer.write([Line("m", {}, {"x": 1})])) is False
    assert recorder.bodies == []


def test_a_refused_write_is_dropped_and_not_raised():
    writer = InfluxWriter(INFLUXDB, httpx.MockTransport(lambda request: httpx.Response(500, text="full")))
    assert asyncio.run(writer.write([Line("m", {}, {"x": 1})])) is False


def test_a_nodes_values_are_tagged_as_the_telemetry_agents_tag_it():
    db = Db()
    node = db.add_node("sto-core-01", "sto", "core")
    expected = NodeTarget(node_id=node, hostname="sto-core-01", target_ip="", site="sto", role="core").tags()

    assert NodeTags(db).of([node]) == {node: expected}


# ── what is written ──────────────────────────────────────────────────────────────────────────────────────────


def test_a_change_is_written_with_its_source_and_a_summary():
    db, recorder = Db(), Recorder()
    node = db.add_node()
    change = ConfigChange(node, ConfigChangeSource.apply, NOW, 3, 1, job_id=7, actor="anna")

    asyncio.run(publisher(db, recorder).config_changed(change))

    (line,) = recorder.lines
    assert line.startswith(f"config_change,node=sto-core-01,node_id={node},role=core,site=sto,source=apply ")
    assert "lines_changed=4i" in line and "via_apply=1i" in line and 'actor="anna"' in line
    assert 'summary="apply: +3 -1 lines by anna (job 7)"' in line


def test_a_shadow_change_writes_an_empty_actor_so_the_column_is_there():
    db, recorder = Db(), Recorder()
    node = db.add_node()

    asyncio.run(publisher(db, recorder).config_changed(ConfigChange(node, ConfigChangeSource.shadow, NOW, 1, 0)))

    assert 'actor=""' in recorder.lines[0] and "via_apply=0i" in recorder.lines[0]


def asset(model: str, version: str, status: SoftwareStatus) -> AssetSoftwareCompliance:
    return AssetSoftwareCompliance(
        asset_id=1, hardware_model=model, os=OS.cisco_iosxe, os_version=version, status=status
    )


def test_compliance_is_written_as_the_counts_acex_sums():
    db, recorder = Db(), Recorder()
    measured, stack = db.add_node("sw1"), db.add_node("stack1")
    results = {
        measured: NodeCompliance(
            configuration=ConfigurationCompliance(
                status=ConfigurationStatus.measured, total_desired=400, compliant_count=380
            ),
            software=SoftwareCompliance(golden_count=1, assets=[asset("C9300-48P", "17.9.4", SoftwareStatus.golden)]),
        ),
        stack: NodeCompliance(
            configuration=ConfigurationCompliance(status=ConfigurationStatus.not_collected),
            software=SoftwareCompliance(
                golden_count=1,
                not_allowed_count=1,
                assets=[
                    asset("C9300-48P", "17.9.4", SoftwareStatus.golden),
                    asset("C9300-48P", "16.12.4", SoftwareStatus.not_allowed),
                ],
            ),
        ),
    }

    asyncio.run(publisher(db, recorder).compliance(results))

    first, second = sorted(recorder.lines, key=lambda line: "stack1" in line)
    assert "configuration_desired=400i,configuration_compliant=380i" in first
    assert "os_version=17.9.4" in first and "software_status=golden" in first and "software_golden=1i" in first
    # Not collected: counted by nobody. Members on different versions: mixed.
    assert "configuration_desired" not in second
    assert "os_version=mixed" in second and "hardware_model=C9300-48P" in second
    assert "software_not_allowed=1i" in second


def test_the_inventory_says_how_old_each_configuration_is_and_the_cves_each_node_is_exposed_to():
    db, recorder = Db(), Recorder()
    collected, never = db.add_node("sw1"), db.add_node("sw2")
    with Session(db.engine) as session:
        session.add(
            StoredDeviceConfig(
                node_instance_id=str(collected),
                hash="h",
                content="x",
                last_collected_at=datetime.now(UTC) - timedelta(hours=3),
            )
        )
        session.commit()
    cves = Cves({collected: {"critical": 2, "high": 1, "untriaged": 1}})

    asyncio.run(publisher(db, recorder, cves).inventory())

    inventory = {line.split(",")[1]: line for line in recorder.lines if line.startswith("inventory,")}
    assert "present=1i" in inventory["node=sw1"] and "configuration_age=108" in inventory["node=sw1"]
    assert "configuration_age" not in inventory["node=sw2"]  # never collected
    cve = {line.split(",")[1]: line for line in recorder.lines if line.startswith("cve,")}
    assert "critical=2i,high=1i,untriaged=1i" in cve["node=sw1"]
    assert "critical=0i,high=0i,untriaged=0i" in cve["node=sw2"]
    assert never != collected
