"""The metrics service and its routes: a query in ACEX's terms becomes the store's, and its answer comes back whole."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from acex.api import auth as _auth
from acex.api.routers.metrics import create_router
from acex.metrics.service import Fold, MetricsService, QueryRun, Window
from acex.metrics.store import MetricStore, StoreError, StoreQuery, StoreRow
from acex.settings.influxdb import InfluxDBSettings
from acex_devkit.drivers import InterfaceIdentity
from acex_devkit.models.metrics import MetricQuery
from acex_devkit.models.telemetry_agent import InfluxDBVersion
from fastapi import FastAPI
from fastapi.testclient import TestClient

ETHERNET = "ethernetCsmacd"
NOW = datetime(2026, 12, 10, 12, 0, 30, tzinfo=UTC)


class Store(MetricStore):
    """Answers each field with the rows given for it, and records the queries it was asked."""

    def __init__(
        self,
        rows: dict[str, list[StoreRow]] | None = None,
        interfaces: list[dict] | None = None,
        turns: list[list[StoreRow]] | None = None,
    ):
        self.rows = rows or {}
        self.interfaces = interfaces or []
        #: When given, the rows of each query in turn, whatever it asks.
        self.turns = turns
        self.asked: list[StoreQuery] = []

    async def query(self, query: StoreQuery) -> list[StoreRow]:
        self.asked.append(query)
        if query.field == "broken":
            raise StoreError("InfluxDB refused the query")
        return self.turns.pop(0) if self.turns is not None else self.rows.get(query.field, [])

    async def label_values(self, table, labels, start, end, filter):
        return [{label: row[label] for label in labels} for row in self.interfaces]


class Broken(Store):
    """A store that does not answer."""

    async def query(self, query: StoreQuery) -> list[StoreRow]:
        raise StoreError("InfluxDB refused the query")


class Naming:
    """Ports named `Gi0/N`, at index N - 1."""

    async def identity(self, node_id, name):
        return InterfaceIdentity(type=ETHERNET, index=int(name.split("/")[1]) - 1) if name.startswith("Gi") else None


SERVICE = MetricsService(InfluxDBSettings(), node_instances=None)


def run(store: Store, scope=None, **query):
    query_run = QueryRun(SERVICE.catalog, store, MetricQuery(**query), Naming(), scope)
    query_run.now = NOW
    return asyncio.run(query_run.answer())


def row(value, ts=None, **labels):
    return StoreRow(labels=labels, timestamp=ts, value=value)


# ── a range ──────────────────────────────────────────────────────────────────────────────────────────────────


def test_a_range_has_a_point_for_every_step_and_none_where_nothing_was_measured():
    assert run(Store(), metric="system.uptime").step == "15s"  # an hour in at most 300 points

    buckets = Window(MetricQuery(metric="m", start="-10m", step="1m"), NOW).buckets()
    store = Store({"uptime": [row(5.0, buckets[1], node="sw1"), row(6.0, buckets[3], node="sw1")]})

    result = run(store, metric="system.uptime", start="-10m", step="1m", group_by=["node"])

    assert result.step == "1m"
    assert result.series[0].timestamps == buckets and len(buckets) == 11  # the step now is begun
    assert result.series[0].values == [None, 5.0, None, 6.0] + [None] * 7


def test_a_step_is_widened_to_keep_a_series_within_max_points():
    window = Window(MetricQuery(metric="m", start="-7d", step="10s", max_points=100), NOW)

    assert window.step == 6048
    assert Window.duration(3600) == "1h" and Window.duration(90) == "90s"


def test_a_rate_in_bits_is_eight_times_the_bytes_per_second():
    store = Store({"in_octets": [row(1000.0, None, node="sw1")]})

    result = run(store, metric="interface.in_octets", transform="rate", unit="bits", mode="instant", group_by=["node"])

    assert (result.unit, result.series[0].value) == ("bits/s", 8000.0)
    assert store.asked[0].transform == "rate" and store.asked[0].step is None


# ── an instant ───────────────────────────────────────────────────────────────────────────────────────────────


def test_top_n_ranks_the_groups_and_keeps_those_without_a_value_last():
    store = Store({"latency": [row(5.0, node="a"), row(None, node="b"), row(9.0, node="c"), row(7.0, node="d")]})

    busiest = run(store, metric="reachability.latency", mode="instant", group_by=["node"], order_by="-value", limit=3)
    calmest = run(store, metric="reachability.latency", mode="instant", group_by=["node"], order_by="value")

    assert [s.labels["node"] for s in busiest.series] == ["c", "d", "a"]
    assert [s.labels["node"] for s in calmest.series] == ["a", "d", "c", "b"]
    assert store.asked[0].descending is True and store.asked[0].limit == 3


# ── interfaces by identity ───────────────────────────────────────────────────────────────────────────────────


def test_grouped_by_node_and_interface_a_series_has_the_interface_by_name_and_identity():
    store = Store({"in_octets": [row(1.0, node_id="1", interface="Gi0/3"), row(2.0, node_id="1", interface="Vlan1")]})

    result = run(
        store, metric="interface.in_octets", transform="rate", mode="instant", group_by=["node_id", "interface"]
    )

    port, vlan = result.series
    assert port.labels == {
        "node_id": "1",
        "interface": "Gi0/3",
        "interface_type": ETHERNET,
        "stack_index": "0",
        "module_index": "0",
        "interface_index": "2",
    }
    assert vlan.labels == {"node_id": "1", "interface": "Vlan1"}  # the driver cannot place it


def test_grouped_by_identity_the_store_groups_by_name_and_the_names_are_folded_here():
    store = Store({"in_octets": [row(1.0, node_id="1", interface="Gi0/1"), row(3.0, node_id="2", interface="Gi0/1")]})

    result = run(
        store,
        metric="interface.in_octets",
        transform="rate",
        mode="instant",
        group_by=["interface_index"],
        series_aggregate="sum",
    )

    assert [(s.labels, s.value) for s in result.series] == [({"interface_index": "0"}, 4.0)]
    assert store.asked[0].group_by == ["node_id", "interface"]


def test_a_filter_on_identity_becomes_the_interfaces_that_have_it():
    interfaces = [{"node_id": "1", "interface": "Gi0/1"}, {"node_id": "1", "interface": "Gi0/2"}]
    store = Store(interfaces=interfaces)

    run(store, metric="interface.in_octets", transform="rate", filter={"interface_index": ["1"], "site": ["HQ"]})

    assert store.asked[0].any_of == [{"node_id": "1", "interface": "Gi0/2"}]
    assert store.asked[0].filter == {"site": ["HQ"]}


# ── derived metrics ──────────────────────────────────────────────────────────────────────────────────────────


def test_utilization_is_the_rate_in_bits_against_the_speed():
    labels = {"node_id": "1", "interface": "Gi0/1", "telemetry_agent": "a"}
    store = Store({"in_octets": [row(125_000.0, **labels)], "speed": [row(100.0, **labels)]})

    result = run(store, metric="interface.in_utilization", mode="instant", group_by=["node_id"])

    assert [(s.labels, s.value) for s in result.series] == [({"node_id": "1"}, 1.0)]  # 1 Mbit/s of 100
    rate, speed = store.asked
    assert (rate.field, rate.transform, speed.field, speed.aggregate) == ("in_octets", "rate", "speed", "last")
    assert rate.group_by == ["node_id", "interface", "telemetry_agent"]


# ── statistics and a baseline ────────────────────────────────────────────────────────────────────────────────


def test_statistics_of_a_series_and_how_far_it_is_from_the_same_window_before():
    stats = Fold.stats([0, 3_600_000, 7_200_000], [1.0, 2.0, 3.0])

    assert (stats.count, stats.min, stats.max, stats.mean, stats.p95, stats.slope) == (3, 1.0, 3.0, 2.0, 3.0, 1.0)
    assert Fold.stats([0], [None]) is None


def test_compare_offset_reads_the_window_before_and_gives_the_deviation():
    window = Window(MetricQuery(metric="m", start="-1h", step="10m"), NOW)
    before = Window(MetricQuery(metric="m", start="-1h", step="10m"), NOW, offset=86400)
    now_rows = [row(10.0, t, node="a") for t in window.buckets()]
    before_rows = [row(v, t, node="a") for t, v in zip(before.buckets(), [1.0, 3.0] * 3, strict=False)]
    store = Store(turns=[now_rows, before_rows])

    result = run(
        store,
        metric="reachability.latency",
        start="-1h",
        step="10m",
        group_by=["node"],
        include=["stats"],
        compare_offset="1d",
    )

    series = result.series[0]
    assert series.values == []  # points were not asked for
    assert series.stats.mean == 10.0 and series.baseline.mean == 2.0 and series.baseline.stddev == 1.0
    assert series.deviation == 8.0
    assert store.asked[1].start == before.start


# ── the device scope and errors ──────────────────────────────────────────────────────────────────────────────


def test_the_device_scope_narrows_every_query_to_the_nodes_the_caller_may_see():
    store = Store()

    run(store, scope={1, 2}, metric="system.uptime", filter={"node_id": ["2", "3"]})
    assert store.asked[-1].filter["node_id"] == ["2"]

    assert run(store, scope={1}, metric="system.uptime", filter={"node_id": ["3"]}).series == []
    assert len(store.asked) == 1  # nothing to ask for


def test_one_query_of_a_batch_failing_says_why_and_the_others_are_answered():
    service = MetricsService(InfluxDBSettings(), node_instances=None)
    store = Store({"uptime": [row(1.0, None)]})
    queries = [
        MetricQuery(metric="system.uptime", mode="instant"),
        MetricQuery(metric="interface.in_errors"),
        MetricQuery(metric="nothing.at_all"),
    ]

    results = [asyncio.run(service.answer(store, q, Naming(), None)) for q in queries]

    assert results[0].series[0].value == 1.0 and results[0].error is None
    assert results[1].error == "interface.in_errors is a counter; read it as a rate or an increase"
    assert results[2].error == "there is no metric 'nothing.at_all'"
    assert [r.error_code for r in results] == [None, "invalid", "invalid"]


def test_a_store_that_does_not_answer_is_told_apart_from_a_query_that_cannot_be_answered():
    """A client shows what it last had and asks again; it does not tell the user the query is wrong."""
    service = MetricsService(InfluxDBSettings(), node_instances=None)
    store = Store({"uptime": [row(1.0, None)]})
    broken = MetricQuery(metric="system.uptime")
    result = asyncio.run(service.answer(Broken(), broken, Naming(), None))
    assert result.error_code == "unavailable" and result.error == "InfluxDB refused the query"
    assert asyncio.run(service.answer(store, broken, Naming(), None)).error_code is None


def test_the_catalog_says_which_metrics_are_collected_now():
    """A client shows nothing of a metric nobody collects; a summed up flag is there where what it sums is."""
    registry = SimpleNamespace(collected_metrics=lambda: {"system.uptime", "interface.oper_status"})
    listed = {m.name: m for m in MetricsService(InfluxDBSettings(), None, registry=registry).list_metrics()}

    assert listed["system.uptime"].collected and listed["health.interfaces_down"].collected
    assert not listed["reachability.latency"].collected and not listed["health.unreachable"].collected
    assert not listed["interface.in_utilization"].collected
    assert not any(m.collected for m in MetricsService(InfluxDBSettings(), None).list_metrics())


# ── the routes ───────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch):
    settings = InfluxDBSettings(url="http://influx:8181", database="acex")
    service = MetricsService(settings, node_instances=None)
    service._store = (
        (settings.url, "acex", None),
        Store({"uptime": [row(42.0, None, node="sw1")]}, interfaces=[{"site": "HQ"}]),
    )
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(metrics=service)))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "x", "roles": ["observability.metrics.read"]}
    with TestClient(app) as client:
        yield client, service, settings


def test_the_catalog_lists_every_metric_with_the_labels_a_query_may_use(client):
    client, _, _ = client
    metrics = {m["name"]: m for m in client.get("/api/v1/observability/metrics").json()}

    assert len(metrics) == 39
    assert "interface_index" in metrics["interface.in_octets"]["query_labels"]
    assert metrics["hardware.fan_status"]["states"]["5"] == "failed"


def test_a_batch_is_answered_in_order(client):
    client, _, _ = client
    body = {"queries": [{"metric": "system.uptime", "mode": "instant", "group_by": ["node"]}, {"metric": "x.y"}]}

    results = client.post("/api/v1/observability/metrics/query", json=body).json()["results"]

    assert results[0]["series"] == [
        {
            "labels": {"node": "sw1"},
            "timestamps": [],
            "values": [],
            "value": 42.0,
            "stats": None,
            "baseline": None,
            "deviation": None,
        }
    ]
    assert results[1]["error"] == "there is no metric 'x.y'"


def test_label_values_take_filters_as_label_equals_value(client):
    client, _, _ = client
    url = "/api/v1/observability/metrics/labels/site/values"

    assert client.get(url, params={"metric": "system.uptime"}).json() == {"label": "site", "values": ["HQ"]}
    assert client.get(url, params={"metric": "system.uptime", "filter": "nonsense"}).status_code == 422
    assert client.get(url, params={"metric": "system.uptime", "filter": "vlan=1"}).status_code == 422


def test_without_influxdb_3_there_are_no_metrics_to_read(client):
    client, service, settings = client
    service._store = None
    settings.version = InfluxDBVersion.v2

    response = client.post("/api/v1/observability/metrics/query", json={"queries": [{"metric": "system.uptime"}]})

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "not_configured"  # a client shows no metrics, and says why once
    assert client.get("/api/v1/observability/metrics").status_code == 200  # the catalog needs no store


def test_reading_metrics_needs_its_permission(monkeypatch):
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(metrics=SERVICE)))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "x", "roles": []}
    monkeypatch.setattr(_auth, "OIDC_ISSUER_URL", "https://idp.example")
    monkeypatch.setattr(_auth, "AUTHZ_MODE", "enforce")
    monkeypatch.setattr(_auth, "_ROLES_CLAIMS", ("roles",))

    with TestClient(app) as client:
        assert client.get("/api/v1/observability/metrics").status_code == 403
