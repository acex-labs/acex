"""Metrics: the catalog of time series, and queries over them."""

import json
from datetime import UTC, datetime
from typing import Annotated

import typer
from acex_devkit.models.metrics import MetricInfo, MetricQuery, MetricResult, QueryMode, SeriesPart, Transform
from pydantic import ValidationError
from rich.table import Table

from acex_cli.output import console, display_list
from acex_cli.sdk import get_sdk

app = typer.Typer(help="Metrics: time series from telemetry")


class MetricsView:
    """Turns command arguments into a query, and an answer into a table."""

    STATS = ["count", "min", "mean", "p95", "max", "stddev", "slope"]

    @staticmethod
    def filters(labels: list[str]) -> dict[str, list[str]]:
        """`site=HQ node=sw1 node=sw2` as a query's filter: values of one label are alternatives."""
        filters: dict[str, list[str]] = {}
        for label in labels:
            name, sep, value = label.partition("=")
            if not sep or not name or not value:
                raise typer.BadParameter(f"{label!r} is not label=value")
            filters.setdefault(name, []).append(value)
        return filters

    @staticmethod
    def number(value: float | None) -> str:
        if value is None:
            return "-"
        return f"{value:.3g}" if 0 < abs(value) < 0.001 else f"{value:,.3f}".rstrip("0").rstrip(".")

    @staticmethod
    def time(epoch_ms: int) -> str:
        return datetime.fromtimestamp(epoch_ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def labels(result: MetricResult) -> list[str]:
        """The label columns: every label any series has, in the order they first appear."""
        return list(dict.fromkeys(name for series in result.series for name in series.labels))

    @classmethod
    def series_name(cls, labels: dict[str, str]) -> str:
        return ",".join(f"{name}={value}" for name, value in labels.items()) or "all"

    @classmethod
    def title(cls, result: MetricResult) -> str:
        unit = f" ({result.unit})" if result.unit else ""
        step = f", step {result.step}" if result.step else ""
        return f"{result.metric}{unit}{step}"

    @classmethod
    def per_series(cls, result: MetricResult, columns: list[str]) -> Table:
        """One row per series: its labels and its value or statistics."""
        labels = cls.labels(result)
        table = Table(title=cls.title(result))
        for column in labels + columns:
            table.add_column(column, justify="right" if column not in labels else "left")
        for series in result.series:
            values = {"value": series.value, **(series.stats.model_dump() if series.stats else {})}
            table.add_row(
                *(series.labels.get(name, "") for name in labels), *(cls.number(values.get(c)) for c in columns)
            )
        return table

    @classmethod
    def points(cls, result: MetricResult) -> Table:
        """One row per point in time, one column per series."""
        table = Table(title=cls.title(result))
        table.add_column("time (UTC)")
        for series in result.series:
            table.add_column(cls.series_name(series.labels), justify="right")
        cells: dict[int, dict[int, float | None]] = {}
        for index, series in enumerate(result.series):
            for ts, value in zip(series.timestamps, series.values, strict=False):
                cells.setdefault(ts, {})[index] = value
        for ts in sorted(cells):
            table.add_row(cls.time(ts), *(cls.number(cells[ts].get(i)) for i in range(len(result.series))))
        return table

    @classmethod
    def show(cls, result: MetricResult, query: MetricQuery) -> None:
        if result.error:
            console.print(f"[red]{result.metric}: {result.error}[/red]")
            raise typer.Exit(1)
        if not result.series:
            console.print(f"No series of {result.metric} matched.")
            return
        if query.mode is QueryMode.instant:
            console.print(cls.per_series(result, ["value"]))
        elif SeriesPart.points in query.include:
            console.print(cls.points(result))
        else:
            console.print(cls.per_series(result, cls.STATS))
        if result.truncated:
            console.print("[yellow]More series matched than were returned: filter or group more narrowly.[/yellow]")


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    columns: str | None = typer.Option(None, "--columns", "-c", help="Comma-separated columns"),
    no_header: bool = typer.Option(False, "--no-header", help="Hide table header"),
):
    """List the metrics ACEX collects."""
    sdk = get_sdk(ctx.obj.get_active_context())
    display_list(
        sdk.observability.metrics.list(),
        format=format,
        columns=columns.split(",") if columns else ["name", "kind", "unit", "description"],
        no_header=no_header,
        model=MetricInfo,
        title="Metrics",
    )


@app.command("query")
def query_cmd(
    ctx: typer.Context,
    metric: str = typer.Argument(..., help="Metric name, e.g. reachability.latency"),
    labels: Annotated[
        list[str] | None, typer.Argument(help="Filters as label=value; a label given twice matches either")
    ] = None,
    range_: str = typer.Option("1h", "--range", "-r", help="How far back from now, e.g. 15m, 1h, 7d"),
    by: Annotated[list[str] | None, typer.Option("--by", help="Label to keep series apart by (repeatable)")] = None,
    instant: bool = typer.Option(False, "--instant", help="One value per series over the whole range"),
    stats: bool = typer.Option(False, "--stats", help="Statistics per series instead of points"),
    rate: bool = typer.Option(False, "--rate", help="A counter as a rate per second"),
    increase: bool = typer.Option(False, "--increase", help="A counter as its growth per step"),
    bits: bool = typer.Option(False, "--bits", help="A metric in bytes as bits"),
    points: int = typer.Option(30, "--points", "-n", help="Points per series at most"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json"),
):
    """Query a metric, e.g. `acex metrics query reachability.latency site=HQ -r 1h --by node_id --stats`."""
    if rate and increase:
        raise typer.BadParameter("--rate and --increase exclude each other")
    try:
        query = MetricQuery(
            metric=metric,
            mode=QueryMode.instant if instant else QueryMode.range,
            start=f"-{range_}",
            filter=MetricsView.filters(labels or []),
            group_by=by or [],
            transform=Transform.rate if rate else Transform.increase if increase else None,
            unit="bits" if bits else None,
            max_points=points,
            include={SeriesPart.stats} if stats else {SeriesPart.points},
        )
    except ValidationError as exc:
        raise typer.BadParameter(str(exc)) from exc
    sdk = get_sdk(ctx.obj.get_active_context())
    result = sdk.observability.metrics.query(query).results[0]
    if format == "json":
        console.print_json(json.dumps(result.model_dump(mode="json")))
        return
    MetricsView.show(result, query)
