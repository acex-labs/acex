"""Metrics and operational state tools: the query each detail asks for, and the answer a model reads."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from acex_devkit.models.metrics import (
    MetricInfo,
    MetricResult,
    MetricsQueryResponse,
    Series,
    SeriesPart,
    SeriesStats,
)
from acex_devkit.models.oper import FactsSnapshot
from acex_devkit.models.state import DeviceFacts
from acex_mcp.app import create_app
from acex_mcp.tools import metrics, oper
from fastmcp.exceptions import ToolError

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
STATS = SeriesStats(count=60, min=1.0, max=9.123456, mean=4.0, p95=8.0, stddev=2.0, slope=0.1)
COMMON = ["node_id", "node", "site"]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def backend(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(metrics, "client", lambda: fake)
    monkeypatch.setattr(oper, "client", lambda: fake)
    return fake


@pytest.fixture
async def tools():
    return await create_app().get_tools()


def _answer(*series: Series, **result) -> MetricsQueryResponse:
    return MetricsQueryResponse(results=[MetricResult(metric="reachability.latency", series=list(series), **result)])


def _sent(backend):
    (query,), _ = backend.observability.metrics.query.call_args
    return query


class TestListMetrics:
    async def test_common_labels_said_once(self, backend, tools):
        backend.observability.metrics.list.return_value = [
            MetricInfo(name="reachability.latency", kind="gauge", unit="ms", description="RTT.", query_labels=COMMON),
            MetricInfo(
                name="interface.in_octets",
                kind="counter",
                unit="bytes",
                interface=True,
                description="Bytes received.",
                query_labels=[*COMMON, "interface"],
            ),
        ]
        answer = (await tools["list_metrics"].run({})).structured_content
        assert answer["common_labels"] == COMMON
        assert answer["metrics"][0]["labels"] == []
        assert answer["metrics"][1]["labels"] == ["interface"]
        assert answer["metrics"][1]["kind"] == "counter"


class TestQueryMetrics:
    async def test_summary_asks_for_statistics_only(self, backend, tools):
        backend.observability.metrics.query.return_value = _answer(Series(labels={"node_id": "24"}, stats=STATS))
        result = await tools["query_metrics"].run({"metric": "reachability.latency", "group_by": ["node_id"]})
        query = _sent(backend)
        assert query.include == {SeriesPart.stats}
        assert query.group_by == ["node_id"]
        series = result.structured_content["series"][0]
        assert series["stats"]["max"] == 9.123
        assert "timestamps" not in series

    async def test_series_asks_for_few_points(self, backend, tools):
        ts = int(NOW.timestamp() * 1000)
        backend.observability.metrics.query.return_value = _answer(
            Series(labels={}, timestamps=[ts, ts + 60_000], values=[1.0, None], stats=STATS), step="1m"
        )
        result = await tools["query_metrics"].run({"metric": "reachability.latency", "detail": "series"})
        query = _sent(backend)
        assert query.include == {SeriesPart.points, SeriesPart.stats}
        assert query.max_points == metrics.Answer.SERIES_POINTS
        series = result.structured_content["series"][0]
        assert series["timestamps"] == ["2026-12-10T08:00:00Z", "2026-12-10T08:01:00Z"]
        assert series["values"] == [1.0, None]

    async def test_full_keeps_the_default_resolution(self, backend, tools):
        backend.observability.metrics.query.return_value = _answer()
        await tools["query_metrics"].run({"metric": "reachability.latency", "detail": "full"})
        assert _sent(backend).max_points == 300

    async def test_passes_the_query_fields_and_reads_the_baseline(self, backend, tools):
        backend.observability.metrics.query.return_value = _answer(
            Series(labels={"site": "cph01"}, stats=STATS, baseline=STATS, deviation=0.5)
        )
        result = await tools["query_metrics"].run(
            {
                "metric": "interface.in_octets",
                "start": "-24h",
                "filter": {"site": ["cph01"]},
                "group_by": ["site"],
                "series_aggregate": "sum",
                "transform": "rate",
                "unit": "bits",
                "compare_offset": "7d",
            }
        )
        query = _sent(backend)
        assert (query.start, query.filter, query.transform, query.unit) == ("-24h", {"site": ["cph01"]}, "rate", "bits")
        assert (query.series_aggregate, query.compare_offset) == ("sum", "7d")
        series = result.structured_content["series"][0]
        assert series["deviation"] == 0.5 and series["baseline"]["mean"] == 4.0

    async def test_instant_value_and_ranking(self, backend, tools):
        backend.observability.metrics.query.return_value = _answer(Series(labels={"node_id": "24"}, value=12.0))
        result = await tools["query_metrics"].run(
            {"metric": "reachability.latency", "mode": "instant", "order_by": "-value", "limit": 5}
        )
        assert (_sent(backend).order_by, _sent(backend).limit) == ("-value", 5)
        assert result.structured_content["series"][0]["value"] == 12.0

    async def test_an_invalid_query_is_refused_before_asking(self, backend, tools):
        with pytest.raises(ToolError, match="Invalid metrics query"):
            await tools["query_metrics"].run({"metric": "reachability.latency", "order_by": "-value"})
        backend.observability.metrics.query.assert_not_called()

    async def test_a_failed_query_says_why(self, backend, tools):
        backend.observability.metrics.query.return_value = _answer(error="counter needs a transform")
        result = await tools["query_metrics"].run({"metric": "reachability.latency"})
        assert result.structured_content == {"metric": "reachability.latency", "error": "counter needs a transform"}

    async def test_truncated_and_empty_answers_say_what_to_do(self, backend, tools):
        backend.observability.metrics.query.return_value = _answer(Series(labels={}, stats=STATS), truncated=True)
        truncated = (await tools["query_metrics"].run({"metric": "reachability.latency"})).structured_content
        assert "order_by" in truncated["note"]
        backend.observability.metrics.query.return_value = _answer()
        empty = (await tools["query_metrics"].run({"metric": "reachability.latency"})).structured_content
        assert "list_metrics" in empty["note"]


class TestGetOperState:
    async def test_reads_snapshots_with_filters(self, backend, tools):
        backend.oper.list.return_value = [
            FactsSnapshot(node_id=24, node="sw1", collected_at=NOW, data=DeviceFacts(vendor="cisco", os="cisco_iosxe"))
        ]
        result = await tools["get_oper_state"].run({"kind": "facts", "site": "cph01"})
        args, kwargs = backend.oper.list.call_args
        assert args == ("facts",) and kwargs["site"] == "cph01" and kwargs["node_id"] is None
        answer = result.structured_content
        assert answer["returned"] == 1 and "note" not in answer
        assert answer["snapshots"][0]["data"]["vendor"] == "cisco"

    async def test_capped_at_limit(self, backend, tools):
        snapshot = FactsSnapshot(node_id=1, collected_at=NOW, data=DeviceFacts(vendor="cisco", os="cisco_iosxe"))
        backend.oper.list.return_value = [snapshot] * 3
        answer = (await tools["get_oper_state"].run({"kind": "facts", "limit": 2})).structured_content
        assert (answer["total"], answer["returned"], len(answer["snapshots"])) == (3, 2, 2)

    async def test_nothing_collected(self, backend, tools):
        backend.oper.list.return_value = []
        answer = (await tools["get_oper_state"].run({"kind": "lldp_neighbors", "node_id": 24})).structured_content
        assert answer["snapshots"] == [] and "No lldp_neighbors state" in answer["note"]
