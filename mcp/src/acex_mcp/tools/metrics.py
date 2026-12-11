"""Metrics: time series that ACE-X's telemetry collects, such as latency, CPU and interface traffic.

A model reads them in two moves: wide first, a summary of statistics per series grouped by node or site, then into
the few series that stand out, with points. The answer is shaped to keep a model's context small: no points unless
asked, numbers to four significant digits, times in ISO 8601.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from acex_devkit.models.metrics import (
    Aggregate,
    MetricInfo,
    MetricQuery,
    MetricResult,
    QueryMode,
    Series,
    SeriesPart,
    SeriesStats,
    Transform,
)
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from ..backend import call, client

READ_ONLY: dict[str, Any] = {"readOnlyHint": True, "openWorldHint": False}


class Detail(StrEnum):
    #: Statistics per series, no points.
    summary = "summary"
    #: Statistics and a few points per series, enough to see a shape.
    series = "series"
    #: Statistics and the points at the server's default resolution.
    full = "full"


class Answer:
    """A metrics answer as a model reads it."""

    #: Points per series that `series` asks for.
    SERIES_POINTS = 60

    @staticmethod
    def number(value: float | None) -> float | None:
        return None if value is None else float(f"{value:.4g}")

    @staticmethod
    def time(epoch_ms: int) -> str:
        return datetime.fromtimestamp(epoch_ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    @classmethod
    def catalog(cls, metrics: list[MetricInfo]) -> dict:
        """The catalog, with the labels every metric has said once rather than on each."""
        first = metrics[0].query_labels if metrics else []
        common = [label for label in first if all(label in m.query_labels for m in metrics)]
        return {
            "common_labels": common,
            "metrics": [cls.metric(metric, common) for metric in metrics],
            "returned": len(metrics),
        }

    @staticmethod
    def metric(metric: MetricInfo, common: list[str]) -> dict:
        row: dict[str, Any] = {
            "name": metric.name,
            "kind": metric.kind,
            "unit": metric.unit,
            "description": metric.description,
            "labels": [label for label in metric.query_labels if label not in common],
        }
        if metric.states:
            row["states"] = metric.states
        if metric.derivation:
            row["derived_from"] = [metric.derivation.counter, metric.derivation.speed]
        return row

    @classmethod
    def stats(cls, stats: SeriesStats | None) -> dict | None:
        if stats is None:
            return None
        return {name: cls.number(value) for name, value in stats.model_dump().items()}

    @classmethod
    def series(cls, series: Series) -> dict:
        row: dict[str, Any] = {"labels": series.labels}
        if series.value is not None:
            row["value"] = cls.number(series.value)
        if series.stats is not None:
            row["stats"] = cls.stats(series.stats)
        if series.baseline is not None:
            row["baseline"] = cls.stats(series.baseline)
            row["deviation"] = cls.number(series.deviation)
        if series.timestamps:
            row["timestamps"] = [cls.time(ts) for ts in series.timestamps]
            row["values"] = [cls.number(value) for value in series.values]
        return row

    @classmethod
    def result(cls, result: MetricResult) -> dict:
        answer: dict[str, Any] = {"metric": result.metric}
        if result.error:
            answer["error"] = result.error
            return answer
        answer.update(unit=result.unit, step=result.step, series=[cls.series(s) for s in result.series])
        answer["returned"] = len(result.series)
        if result.truncated:
            answer["note"] = (
                "More series matched than were returned. Filter on fewer nodes or interfaces, group by a coarser "
                "label, or rank them with mode=instant, order_by='-value' and a limit."
            )
        elif not result.series:
            answer["note"] = (
                "No data matched. Check the filter's labels and values against list_metrics(), or widen the window."
            )
        return answer


class MetricsTools:
    """The tools. Each is a plain function to FastMCP, which builds its schema from the signature."""

    @staticmethod
    async def list_metrics() -> dict:
        """List the metrics ACE-X collects as time series: reachability, system, hardware and interfaces.

        Read this before query_metrics() to pick a metric by name and see which labels it can be filtered and
        grouped on. `common_labels` are on every metric (node_id, node, site, availability_zone, region,
        telemetry_agent); each metric's `labels` are its own, such as `interface` for an interface metric.

        `kind` says how to query it:
          gauge    a level, such as latency or CPU: query as it is.
          counter  a count since the device last started, such as interface.in_octets: always query it with
                   transform="rate" (per second) or "increase" (growth per step); its own value means nothing.
          state    a value from a fixed set, decoded by `states`, such as interface.oper_status.
        A metric with `derived_from` is computed by the server from a counter and a speed, e.g. utilization.
        """
        metrics = await call(client().observability.metrics.list, doing="listing the metric catalog")
        return Answer.catalog(metrics)

    @staticmethod
    async def query_metrics(
        metric: str,
        start: str = "-1h",
        end: str = "now",
        filter: dict[str, list[str]] | None = None,
        group_by: list[str] | None = None,
        aggregate: Aggregate = Aggregate.mean,
        series_aggregate: Aggregate = Aggregate.mean,
        transform: Transform | None = None,
        unit: Literal["bits"] | None = None,
        mode: QueryMode = QueryMode.range,
        order_by: Literal["value", "-value"] | None = None,
        limit: int | None = None,
        compare_offset: str | None = None,
        detail: Detail = Detail.summary,
    ) -> dict:
        """Query one metric over a window of time: statistics per series, and points when asked for.

        Work wide, then narrow. Start with the default detail="summary", grouped by node_id or site over the
        scope of the question, and compare the series' statistics (min, max, mean, p95, stddev, and slope: the
        trend per hour). Then query again, filtered to the few series that stand out, with detail="series" to
        see their shape. Use "full" only when the resolution matters, it returns many points.

        Args:
            metric: A name from list_metrics(), e.g. "reachability.latency" or "interface.in_octets".
            start: Start of the window: relative such as "-1h", "-24h", "-7d", or ISO 8601 in UTC.
            end: End of the window: "now", relative, or ISO 8601.
            filter: Label values to keep, e.g. {"site": ["cph01"], "node_id": ["24", "25"]}. Values of one
                label are alternatives; several labels must all match. node_id is from find_nodes().
            group_by: Labels that keep series apart, e.g. ["node_id"] or ["node_id", "interface"]. Without it,
                every matching series is folded into one.
            aggregate: How values are folded within one series and step: mean, min, max, sum, count, last, p95.
            series_aggregate: How the series of one group are folded together. Total traffic of a site is
                aggregate="mean", series_aggregate="sum", group_by=["site"].
            transform: Required for a counter: "rate" (per second) or "increase" (growth per step, or over the
                window of an instant query). Not for a gauge.
            unit: "bits" reads a metric counted in bytes as bits, e.g. traffic in bits/s.
            mode: "range" for series over the window; "instant" for one value per series over the whole window,
                such as aggregate="last" over start="-5m" for "now", or the busiest with order_by and limit.
            order_by: Instant only: "-value" ranks the highest first, "value" the lowest.
            limit: Instant only, with order_by: how many series to return, e.g. the top 10.
            compare_offset: The same window this long ago, e.g. "1d" or "7d", as a baseline. Each series then
                has `baseline` statistics and `deviation`: how far its mean is from the baseline's, in the
                baseline's standard deviations. Use it to tell what is unusual from what is normal for it.
            detail: "summary" (statistics only, the default), "series" (statistics and about 60 points) or
                "full" (statistics and up to 300 points).

        Returns the metric, its `unit` (following transform and unit, e.g. "bytes/s"), the `step` between points,
        and `series`, each with its `labels` and `stats`; `value` for an instant query; `timestamps` and
        `values` (null where there was no data) with points. A query the server cannot answer has `error`.
        """
        include = {SeriesPart.stats} if detail == Detail.summary else {SeriesPart.points, SeriesPart.stats}
        max_points = Answer.SERIES_POINTS if detail == Detail.series else MetricQuery.model_fields["max_points"].default
        try:
            query = MetricQuery(
                metric=metric,
                mode=mode,
                start=start,
                end=end,
                filter=filter or {},
                group_by=group_by or [],
                aggregate=aggregate,
                series_aggregate=series_aggregate,
                transform=transform,
                unit=unit,
                order_by=order_by,
                limit=limit,
                compare_offset=compare_offset,
                include=include,
                max_points=max_points,
            )
        except ValidationError as exc:
            raise ToolError(f"Invalid metrics query: {exc}") from exc
        response = await call(client().observability.metrics.query, query, doing=f"querying {metric}")
        return Answer.result(response.results[0])


def register(mcp: FastMCP) -> None:
    mcp.tool(MetricsTools.list_metrics, annotations=READ_ONLY)
    mcp.tool(MetricsTools.query_metrics, annotations=READ_ONLY)
