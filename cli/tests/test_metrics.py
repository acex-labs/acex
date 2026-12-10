"""The metrics and oper commands, against a fake client."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from acex_cli import output
from acex_cli.commands import metrics, oper
from acex_devkit.models.metrics import (
    MetricInfo,
    MetricResult,
    MetricsQueryResponse,
    QueryMode,
    Series,
    SeriesPart,
    SeriesStats,
    Transform,
)
from acex_devkit.models.oper import FactsSnapshot, LldpNeighborsSnapshot, OperKindInfo, OperLldpNeighbor
from acex_devkit.models.state import DeviceFacts
from typer.testing import CliRunner

NOW = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
TS = int(NOW.timestamp() * 1000)
STATS = SeriesStats(count=60, min=1.0, max=9.0, mean=4.25, p95=8.0, stddev=2.0, slope=0.1)

runner = CliRunner()


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.setattr(output.console, "width", 200)
    fake = MagicMock()
    monkeypatch.setattr(metrics, "get_sdk", lambda context: fake)
    monkeypatch.setattr(oper, "get_sdk", lambda context: fake)
    return fake


def _answer(*series: Series, **result) -> MetricsQueryResponse:
    return MetricsQueryResponse(
        results=[MetricResult(metric="reachability.latency", unit="ms", step="1m", series=list(series), **result)]
    )


def _invoke(app, *args: str):
    return runner.invoke(app, list(args), obj=MagicMock())


def _sent(sdk):
    (query,), _ = sdk.observability.metrics.query.call_args
    return query


def test_list(sdk):
    sdk.observability.metrics.list.return_value = [
        MetricInfo(name="reachability.latency", kind="gauge", unit="ms", description="RTT.", query_labels=["node_id"])
    ]
    result = _invoke(metrics.app, "list")
    assert result.exit_code == 0, result.output
    assert "reachability.latency" in result.output and "gauge" in result.output


def test_query_stats_grouped(sdk):
    sdk.observability.metrics.query.return_value = _answer(Series(labels={"node_id": "24"}, stats=STATS))
    result = _invoke(
        metrics.app, "query", "reachability.latency", "site=HQ", "site=DC", "-r", "6h", "--by", "node_id", "--stats"
    )
    assert result.exit_code == 0, result.output
    query = _sent(sdk)
    assert query.filter == {"site": ["HQ", "DC"]} and query.group_by == ["node_id"]
    assert query.start == "-6h" and query.include == {SeriesPart.stats}
    assert "4.25" in result.output and "24" in result.output


def test_query_points_one_column_per_series(sdk):
    sdk.observability.metrics.query.return_value = _answer(
        Series(labels={"node": "sw1"}, timestamps=[TS, TS + 60_000], values=[1.5, None]),
        Series(labels={"node": "sw2"}, timestamps=[TS + 60_000], values=[2.0]),
    )
    result = _invoke(metrics.app, "query", "reachability.latency", "--by", "node")
    assert result.exit_code == 0, result.output
    assert "node=sw1" in result.output and "node=sw2" in result.output
    assert "2026-12-10 08:01:00" in result.output
    assert _sent(sdk).include == {SeriesPart.points}


def test_query_counter_instant_in_bits(sdk):
    sdk.observability.metrics.query.return_value = _answer(Series(labels={"node_id": "24"}, value=1234567.0))
    result = _invoke(metrics.app, "query", "interface.in_octets", "--instant", "--rate", "--bits")
    assert result.exit_code == 0, result.output
    query = _sent(sdk)
    assert (query.mode, query.transform, query.unit) == (QueryMode.instant, Transform.rate, "bits")
    assert "1,234,567" in result.output


def test_query_refuses_rate_and_increase(sdk):
    result = _invoke(metrics.app, "query", "interface.in_octets", "--rate", "--increase")
    assert result.exit_code != 0
    sdk.observability.metrics.query.assert_not_called()


def test_query_refuses_a_filter_without_a_value(sdk):
    result = _invoke(metrics.app, "query", "reachability.latency", "site")
    assert result.exit_code != 0
    sdk.observability.metrics.query.assert_not_called()


def test_query_error_exits_non_zero(sdk):
    sdk.observability.metrics.query.return_value = _answer(error="no store")
    result = _invoke(metrics.app, "query", "reachability.latency")
    assert result.exit_code == 1 and "no store" in result.output


def test_oper_show_facts(sdk):
    sdk.oper.list.return_value = [
        FactsSnapshot(node_id=24, node="sw1", collected_at=NOW, data=DeviceFacts(vendor="cisco", os="cisco_iosxe"))
    ]
    result = _invoke(oper.app, "show", "facts", "--node-id", "24", "--site", "HQ")
    assert result.exit_code == 0, result.output
    args, kwargs = sdk.oper.list.call_args
    assert kwargs["node_id"] == [24] and kwargs["site"] == "HQ"
    assert "cisco_iosxe" in result.output


def test_oper_show_neighbours_one_row_each(sdk):
    neighbours = [OperLldpNeighbor(local_interface=f"Gi1/0/{i}", remote_device=f"sw{i}") for i in (1, 2)]
    sdk.oper.list.return_value = [LldpNeighborsSnapshot(node_id=24, node="sw0", collected_at=NOW, data=neighbours)]
    result = _invoke(oper.app, "show", "lldp_neighbors", "-f", "csv")
    assert result.exit_code == 0, result.output
    lines = result.output.strip().splitlines()
    assert lines[0].startswith("node_id,node,collected_at,local_interface")
    assert len(lines) == 3


def test_oper_kinds(sdk):
    sdk.oper.kinds.return_value = [OperKindInfo(kind="facts", description="What the device says it is.")]
    result = _invoke(oper.app, "kinds")
    assert result.exit_code == 0, result.output
    assert "facts" in result.output
