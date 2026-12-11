"""Tests for the metrics and oper resources via respx mocks."""

from __future__ import annotations

import json

import pytest
import respx
from acex_client.auth import NullAuthProvider
from acex_client.exceptions import AcexNotFoundError, AcexServerError
from acex_client.http import RestClient
from acex_client.resources.observability import ObservabilityNamespace
from acex_client.resources.oper import Oper
from acex_devkit.models.metrics import MetricQuery, QueryMode, SeriesPart, Transform
from acex_devkit.models.oper import FactsSnapshot, FactsUpload, LldpNeighborsSnapshot, OperKind
from acex_devkit.models.state import DeviceFacts
from httpx import Response

BASE = "http://test/api/v1"

FACTS = {"vendor": "cisco", "os": "cisco_iosxe", "os_version": "17.9.4", "serial_number": "FOC123"}


@pytest.fixture
def rest():
    r = RestClient(BASE, NullAuthProvider(), timeout=5.0)
    try:
        yield r
    finally:
        r.close()


@pytest.fixture
def metrics(rest):
    return ObservabilityNamespace(rest).metrics


@pytest.fixture
def oper(rest):
    return Oper(rest)


@respx.mock
def test_list_metrics(metrics):
    respx.get(f"{BASE}/observability/metrics").mock(
        return_value=Response(
            200,
            json=[
                {
                    "name": "interface.in_octets",
                    "unit": "bytes",
                    "kind": "counter",
                    "interface": True,
                    "description": "Bytes received.",
                    "query_labels": ["node_id", "site", "interface"],
                }
            ],
        )
    )
    catalog = metrics.list()
    assert catalog[0].name == "interface.in_octets"
    assert catalog[0].query_labels == ["node_id", "site", "interface"]


@respx.mock
def test_label_values_sends_filters_as_label_equals_value(metrics):
    route = respx.get(f"{BASE}/observability/metrics/labels/node/values").mock(
        return_value=Response(200, json={"label": "node", "values": ["sw1", "sw2"]})
    )
    values = metrics.label_values("node", metric="reachability.latency", filter={"site": ["HQ", "DC1"]})
    assert values.values == ["sw1", "sw2"]
    params = route.calls.last.request.url.params
    assert params["metric"] == "reachability.latency"
    assert params.get_list("filter") == ["site=HQ", "site=DC1"]
    assert "start" not in params


@respx.mock
def test_query_posts_the_batch_and_reads_each_result(metrics):
    route = respx.post(f"{BASE}/observability/metrics/query").mock(
        return_value=Response(
            200,
            json={
                "results": [
                    {
                        "metric": "interface.in_octets",
                        "unit": "bytes/s",
                        "step": "1m",
                        "series": [
                            {
                                "labels": {"node_id": "1"},
                                "stats": {
                                    "count": 60,
                                    "min": 1.0,
                                    "max": 9.0,
                                    "mean": 4.0,
                                    "p95": 8.0,
                                    "stddev": 2.0,
                                    "slope": 0.1,
                                },
                            }
                        ],
                    },
                    {"metric": "nope", "error": "no metric nope"},
                ]
            },
        )
    )
    answer = metrics.query(
        MetricQuery(
            metric="interface.in_octets",
            transform=Transform.rate,
            group_by=["node_id"],
            include={SeriesPart.stats},
        ),
        {"metric": "nope", "mode": QueryMode.instant},
    )
    body = json.loads(route.calls.last.request.content)
    assert body["queries"][0]["include"] == ["stats"]
    assert body["queries"][0]["transform"] == "rate"
    assert body["queries"][1]["mode"] == "instant"
    assert answer.results[0].series[0].stats.mean == 4.0
    assert answer.results[1].error == "no metric nope"


@respx.mock
def test_query_without_a_metric_store(metrics):
    respx.post(f"{BASE}/observability/metrics/query").mock(return_value=Response(503, json={"detail": "no store"}))
    with pytest.raises(AcexServerError):
        metrics.query(MetricQuery(metric="reachability.latency"))


@respx.mock
def test_oper_kinds(oper):
    respx.get(f"{BASE}/oper").mock(
        return_value=Response(200, json=[{"kind": "facts", "description": "What the device says it is."}])
    )
    assert oper.kinds()[0].kind is OperKind.facts


@respx.mock
def test_oper_list_reads_each_kind_of_snapshot(oper):
    route = respx.get(f"{BASE}/oper/lldp_neighbors").mock(
        return_value=Response(
            200,
            json=[
                {
                    "kind": "lldp_neighbors",
                    "node_id": 1,
                    "node": "sw1",
                    "collected_at": "2026-12-10T08:00:00Z",
                    "data": [{"local_interface": "Gi1/0/1", "remote_device": "sw2", "remote_node_id": 2}],
                }
            ],
        )
    )
    snapshots = oper.list("lldp_neighbors", node_id=[1, 2], site="HQ")
    assert isinstance(snapshots[0], LldpNeighborsSnapshot)
    assert snapshots[0].data[0].remote_node_id == 2
    params = route.calls.last.request.url.params
    assert params.get_list("node_id") == ["1", "2"]
    assert params["site"] == "HQ"
    assert "region" not in params


@respx.mock
def test_oper_get(oper):
    respx.get(f"{BASE}/oper/facts/1").mock(
        return_value=Response(
            200, json={"kind": "facts", "node_id": 1, "collected_at": "2026-12-10T08:00:00Z", "data": FACTS}
        )
    )
    snapshot = oper.get(OperKind.facts, 1)
    assert isinstance(snapshot, FactsSnapshot)
    assert snapshot.data.serial_number == "FOC123"


@respx.mock
def test_oper_get_without_a_snapshot(oper):
    respx.get(f"{BASE}/oper/facts/9").mock(return_value=Response(404, json={"detail": "none"}))
    with pytest.raises(AcexNotFoundError):
        oper.get("facts", 9)


@respx.mock
def test_oper_upload(oper):
    route = respx.post(f"{BASE}/oper/snapshots").mock(
        return_value=Response(
            200, json={"node_id": 1, "kind": "facts", "changed": True, "collected_at": "2026-12-10T08:00:00Z"}
        )
    )
    result = oper.upload(FactsUpload(node_id=1, data=DeviceFacts(**FACTS)))
    assert result.changed is True
    body = json.loads(route.calls.last.request.content)
    assert body["kind"] == "facts" and body["node_id"] == 1 and body["data"]["os"] == "cisco_iosxe"
