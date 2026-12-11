"""Answers metric queries in ACEX's terms: checks them against the catalog, reads the store, and does the rest.

The rest is what the store cannot: interfaces by identity, derived metrics, gaps filled, statistics and a baseline.
"""

import asyncio
import logging
import math
import re
from datetime import UTC, datetime, timedelta

from acex.interface_naming import NodeInterfaceNaming
from acex.metrics.store import InfluxV3MetricStore, MetricStore, StoreError, StoreQuery, StoreRow
from acex.settings.influxdb import InfluxDBSettings
from acex_devkit.drivers import InterfaceIdentity
from acex_devkit.metrics import INTERFACE_IDENTITY, INTERFACE_NAME, NUMERIC_LABELS, MetricCatalog
from acex_devkit.models.metrics import (
    Aggregate,
    LabelValues,
    MetricDefinition,
    MetricInfo,
    MetricQuery,
    MetricResult,
    MetricsQueryRequest,
    MetricsQueryResponse,
    QueryMode,
    Series,
    SeriesPart,
    SeriesStats,
    Transform,
)
from acex_devkit.models.telemetry_agent import InfluxDBVersion
from fastapi import HTTPException

logger = logging.getLogger("acex.metrics")

#: The most series one answer has; more set `truncated`.
MAX_SERIES = 1000
#: The labels of an interface that the store has, by which its identity is resolved.
INTERFACE_KEY = ["node_id", INTERFACE_NAME]
#: The labels that tell one interface's series from another's: whoever measured it is one of them.
INTERFACE_SERIES = ["node_id", INTERFACE_NAME, "telemetry_agent"]
#: Each label of an interface's identity, and the field of `InterfaceIdentity` it is.
IDENTITY_FIELDS = {
    "interface_type": "type",
    "stack_index": "stack_index",
    "module_index": "module_index",
    "interface_index": "index",
}


class Window:
    """A query's window as moments in time, and the width of its steps: the one asked for, widened to keep a series
    within `max_points`, and chosen from `STEPS` when none is asked for."""

    UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
    DURATION = re.compile(r"^(\d+)([smhdw])$")
    STEPS = [10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 604800]

    def __init__(self, query: MetricQuery, now: datetime, offset: int = 0):
        self.start = self.moment(query.start, now) - timedelta(seconds=offset)
        self.end = self.moment(query.end, now) - timedelta(seconds=offset)
        if self.end <= self.start:
            raise ValueError("the window ends before it starts")
        needed = math.ceil((self.end - self.start).total_seconds() / query.max_points)
        chosen = next((step for step in self.STEPS if step >= needed), math.ceil(needed / 86400) * 86400)
        self.step = max(self.seconds(query.step), needed) if query.step else chosen

    def buckets(self) -> list[int]:
        """The start of each step of the window in epoch milliseconds, aligned as the store aligns them."""
        first = int(self.start.timestamp()) // self.step * self.step
        return [t * 1000 for t in range(first, math.ceil(self.end.timestamp()), self.step)]

    @classmethod
    def seconds(cls, duration: str) -> int:
        number, unit = cls.DURATION.match(duration).groups()
        return int(number) * cls.UNITS[unit]

    @classmethod
    def moment(cls, value: str, now: datetime) -> datetime:
        if value == "now":
            return now
        if value.startswith("-"):
            return now - timedelta(seconds=cls.seconds(value[1:]))
        moment = datetime.fromisoformat(value)
        return moment if moment.tzinfo else moment.replace(tzinfo=UTC)

    @classmethod
    def duration(cls, seconds: int) -> str:
        unit, size = next((unit, size) for unit, size in cls.UNITS.items() if seconds % size == 0)
        return f"{seconds // size}{unit}"


class Fold:
    """Aggregates in Python, for what the store cannot fold: series joined after interfaces are resolved, and
    derived metrics. Values already folded are folded again, so a mean of these is a mean of means."""

    @staticmethod
    def of(aggregate: Aggregate, values: list[float | None]) -> float | None:
        present = [v for v in values if v is not None]
        if not present:
            return None
        match aggregate:
            case Aggregate.mean:
                return sum(present) / len(present)
            case Aggregate.min:
                return min(present)
            case Aggregate.max:
                return max(present)
            case Aggregate.sum | Aggregate.count:
                return sum(present)
            case Aggregate.last:
                return present[-1]
            case Aggregate.p95:
                return Fold.percentile(present, 0.95)

    @staticmethod
    def percentile(values: list[float], share: float) -> float:
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, max(0, math.ceil(share * len(ordered)) - 1))]

    @staticmethod
    def stats(timestamps: list[int], values: list[float | None]) -> SeriesStats | None:
        """The statistics of a series' points; the slope is a least-squares line's, per hour."""
        points = [(t, v) for t, v in zip(timestamps, values, strict=True) if v is not None]
        if not points:
            return None
        ys = [v for _, v in points]
        mean = sum(ys) / len(ys)
        hours = [t / 3_600_000 for t, _ in points]
        x_mean = sum(hours) / len(hours)
        spread = sum((x - x_mean) ** 2 for x in hours)
        slope = sum((x - x_mean) * (y - mean) for x, y in zip(hours, ys, strict=True)) / spread if spread else 0.0
        return SeriesStats(
            count=len(ys),
            min=min(ys),
            max=max(ys),
            mean=mean,
            p95=Fold.percentile(ys, 0.95),
            stddev=math.sqrt(sum((y - mean) ** 2 for y in ys) / len(ys)),
            slope=slope,
        )


class Groups:
    """The values of a query per group of labels: per step for a range, under None for an instant query."""

    def __init__(self):
        self.labels: dict[tuple, dict[str, str]] = {}
        self.values: dict[tuple, dict[int | None, list[float | None]]] = {}
        self.truncated = False

    @staticmethod
    def key(labels: dict[str, str]) -> tuple:
        return tuple(sorted(labels.items()))

    def add(self, labels: dict[str, str], timestamp: int | None, value: float | None) -> None:
        key = self.key(labels)
        self.labels.setdefault(key, labels)
        self.values.setdefault(key, {}).setdefault(timestamp, []).append(value)

    def folded(self, aggregate: Aggregate) -> dict[tuple, dict[int | None, float | None]]:
        return {key: {t: Fold.of(aggregate, v) for t, v in steps.items()} for key, steps in self.values.items()}


class QueryRun:
    """One query of a batch, answered."""

    def __init__(
        self, catalog: MetricCatalog, store: MetricStore, query: MetricQuery, naming: NodeInterfaceNaming, scope
    ):
        self.catalog = catalog
        self.store = store
        self.query = query
        self.definition: MetricDefinition = catalog.get(query.metric)
        self.naming = naming
        #: The nodes the caller may see; None for all of them.
        self.scope: set[int] | None = scope
        self.now = datetime.now(UTC)
        instant = query.mode is QueryMode.instant
        wanted = list(query.group_by)
        #: Grouped by identity, the store groups by interface name and node, resolved and folded here.
        self.by_identity = any(label in INTERFACE_IDENTITY for label in wanted)
        #: Grouped by node and interface name, each group also has the interface's identity.
        self.with_identity = not self.by_identity and {"node_id", INTERFACE_NAME} <= set(wanted)
        groups = [label for label in wanted if label not in INTERFACE_IDENTITY]
        if self.by_identity:
            groups += [label for label in INTERFACE_KEY if label not in groups]
        if self.definition and self.definition.derivation is not None:
            groups += [label for label in INTERFACE_SERIES if label not in groups]
        self.store_groups = groups
        #: The store's groups are finer than the query's, so they are folded again here.
        self.folds_here = groups != wanted
        self.instant = instant

    async def answer(self) -> MetricResult:
        query = self.query
        window = Window(query, self.now)
        unit = self.catalog.unit_of(self.definition, query)
        step = None if self.instant else Window.duration(window.step)
        filter = self.scoped_filter()
        if filter is None:
            return MetricResult(metric=query.metric, unit=unit, step=step)
        any_of = await self.identity_filter(filter, window)
        groups, truncated = await self.groups(window, filter, any_of, self.instant)
        keys = self.ranked(groups) if self.instant and query.order_by else list(groups)
        if len(keys) > MAX_SERIES:
            keys, truncated = keys[:MAX_SERIES], True
        buckets = window.buckets()
        series = []
        for key in keys:
            labels, values = groups[key]
            item = Series(labels=labels)
            if self.instant:
                item.value = values.get(None)
            elif SeriesPart.points in query.include:
                item.timestamps, item.values = buckets, [values.get(t) for t in buckets]
            series.append(item)
        if SeriesPart.stats in query.include:
            points = groups if not self.instant else (await self.groups(window, filter, any_of, False))[0]
            await self.add_stats(series, window, points, filter, any_of)
        return MetricResult(metric=query.metric, unit=unit, step=step, series=series, truncated=truncated)

    def ranked(self, groups: dict) -> list[tuple]:
        """The groups of an instant query, highest first for `-value`, those without a value last, `limit` of them."""
        value = {key: values.get(None) for key, (_, values) in groups.items()}
        present = sorted((k for k in groups if value[k] is not None), key=lambda k: value[k])
        if self.query.order_by.startswith("-"):
            present.reverse()
        keys = present + [k for k in groups if value[k] is None]
        return keys[: self.query.limit] if self.query.limit else keys

    async def add_stats(self, series: list[Series], window: Window, points: dict, filter, any_of) -> None:
        """Statistics of each series over its points, and with `compare_offset` the same of the window before."""
        self.fill_stats(series, window, points, "stats")
        if not self.query.compare_offset:
            return
        before = Window(self.query, self.now, offset=Window.seconds(self.query.compare_offset))
        earlier, _ = await self.groups(before, filter, any_of, False)
        self.fill_stats(series, before, earlier, "baseline")
        for item in series:
            if item.stats and item.baseline and item.baseline.stddev > 0:
                item.deviation = (item.stats.mean - item.baseline.mean) / item.baseline.stddev

    @staticmethod
    def fill_stats(series: list[Series], window: Window, points: dict, part: str) -> None:
        buckets = window.buckets()
        for item in series:
            values = points.get(Groups.key(item.labels), ({}, {}))[1]
            setattr(item, part, Fold.stats(buckets, [values.get(t) for t in buckets]))

    def scoped_filter(self) -> dict[str, list[str]] | None:
        """The filter with the caller's device scope added; None when the scope leaves no node."""
        filter = dict(self.catalog.normalized(self.query).filter)
        if self.scope is None:
            return filter
        allowed = {str(node_id) for node_id in self.scope}
        nodes = [node for node in filter.get("node_id", sorted(allowed)) if node in allowed]
        if not nodes:
            return None
        filter["node_id"] = nodes
        return filter

    async def identity_filter(self, filter: dict[str, list[str]], window: Window) -> list[dict[str, str]] | None:
        """For a filter on an interface's identity, the interfaces (node and name) that have it, taken out of
        `filter`; None for a filter without one."""
        wanted = {label: set(filter.pop(label)) for label in list(filter) if label in INTERFACE_IDENTITY}
        if not wanted:
            return None
        found = await self.store.label_values(
            self.table_of(self.definition), INTERFACE_KEY, window.start, window.end, filter
        )
        matching = []
        for row in found:
            labels = self.identity_labels(await self.identity(row))
            if labels and all(labels[label] in values for label, values in wanted.items()):
                matching.append(row)
        return matching

    async def groups(self, window: Window, filter, any_of, instant: bool) -> tuple[dict, bool]:
        """Per group of the query, its labels and its values by step (None for an instant query's one value)."""
        step = None if instant else window.step
        if self.definition.derivation is not None:
            rows, truncated = await self.derived_rows(window, step, filter, any_of)
        else:
            rows, truncated = await self.rows(
                self.definition,
                self.query.transform,
                self.query.aggregate,
                self.query.series_aggregate,
                window,
                step,
                filter,
                any_of,
                ranked=instant and not self.folds_here,
            )
        groups = Groups()
        scale = 8 if self.query.unit == "bits" else 1
        for row in rows:
            labels = await self.labels_of(row)
            groups.add(labels, row.timestamp, row.value * scale if row.value is not None else None)
        # Groups the store folded have one value per step, which `last` keeps as it is.
        folded = groups.folded(self.query.series_aggregate if self.folds_here else Aggregate.last)
        return {key: (groups.labels[key], folded[key]) for key in groups.labels}, truncated

    async def labels_of(self, row: StoreRow) -> dict[str, str]:
        """A row's labels as the query asked for them: an interface by identity, or by name and identity."""
        wanted = self.query.group_by
        labels = {label: row.labels.get(label, "") for label in wanted if label not in INTERFACE_IDENTITY}
        if self.by_identity or self.with_identity:
            identity = self.identity_labels(await self.identity(row.labels))
            if self.by_identity:
                labels |= {label: identity.get(label, "") for label in wanted if label in INTERFACE_IDENTITY}
            else:
                labels |= identity
        return labels

    async def rows(
        self, definition, transform, aggregate, series_aggregate, window, step, filter, any_of, ranked=False
    ) -> tuple[list[StoreRow], bool]:
        query = self.query
        descending = query.order_by.startswith("-") if ranked and query.order_by else None
        store_query = StoreQuery(
            table=self.table_of(definition),
            field=self.field_of(definition),
            series_labels=self.catalog.stored_labels_of(definition),
            start=window.start,
            end=window.end,
            step=step,
            filter=filter,
            any_of=any_of,
            group_by=self.store_groups,
            aggregate=aggregate,
            series_aggregate=series_aggregate,
            transform=transform,
            descending=descending,
            limit=query.limit if descending is not None else None,
            max_rows=MAX_SERIES * (len(window.buckets()) if step else 1),
        )
        rows = await self.store.query(store_query)
        if len(rows) <= store_query.max_rows:
            return rows, False
        # One row more than asked for: there are more groups. The last group may be cut short, so it goes.
        rows = rows[: store_query.max_rows]
        return [row for row in rows if row.labels != rows[-1].labels], True

    async def derived_rows(self, window, step, filter, any_of) -> tuple[list[StoreRow], bool]:
        """A utilization: per interface and step, the rate of its counter in bits against its speed, in percent."""
        derivation = self.definition.derivation
        counter, speed = self.catalog.get(derivation.counter), self.catalog.get(derivation.speed)
        rates, truncated = await self.rows(
            counter, Transform.rate, self.query.aggregate, Aggregate.mean, window, step, filter, any_of
        )
        speeds, _ = await self.rows(speed, None, Aggregate.last, Aggregate.max, window, step, filter, any_of)
        mbits = {(Groups.key(row.labels), row.timestamp): row.value for row in speeds}
        rows = []
        for row in rates:
            capacity = mbits.get((Groups.key(row.labels), row.timestamp))
            value = row.value * 8 / (capacity * 1_000_000) * 100 if row.value is not None and capacity else None
            rows.append(StoreRow(labels=row.labels, timestamp=row.timestamp, value=value))
        return rows, truncated

    async def identity(self, labels: dict[str, str]) -> InterfaceIdentity | None:
        node_id, name = labels.get("node_id"), labels.get(INTERFACE_NAME)
        if not node_id or not name or not node_id.isdigit():
            return None
        return await self.naming.identity(int(node_id), name)

    @staticmethod
    def identity_labels(identity: InterfaceIdentity | None) -> dict[str, str]:
        if identity is None:
            return {}
        return {label: str(getattr(identity, field)) for label, field in IDENTITY_FIELDS.items()}

    @staticmethod
    def table_of(definition: MetricDefinition) -> str:
        return definition.name.split(".", 1)[0]

    @staticmethod
    def field_of(definition: MetricDefinition) -> str:
        return definition.name.split(".", 1)[1]


class MetricsService:
    """The metrics API: the catalog, values of labels, and batches of queries, read from the configured store."""

    #: How far back the values of a label are looked for by default.
    LABEL_WINDOW = "-24h"

    #: What a client is told when there is nothing to read from, beside why: it shows no metrics at all.
    NOT_CONFIGURED = "not_configured"
    #: ...and when the store does not answer now: it shows what it last had, and asks again.
    UNAVAILABLE = "unavailable"

    def __init__(
        self,
        influxdb_settings: InfluxDBSettings,
        node_instances,
        catalog: MetricCatalog | None = None,
        registry=None,
    ):
        self.influxdb_settings = influxdb_settings
        self.node_instances = node_instances
        #: The telemetry registry, which tells which metrics some agent collects.
        self.registry = registry
        self.catalog = catalog or MetricCatalog()
        self._store: tuple[tuple, MetricStore] | None = None

    def store(self) -> MetricStore:
        """The store of the primary InfluxDB output; 503 when there is no InfluxDB 3 to read."""
        output = self.influxdb_settings.primary_output
        if output is None or output.version != InfluxDBVersion.v3:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": self.NOT_CONFIGURED,
                    "message": "Metrics are read from InfluxDB 3, and none is configured",
                },
            )
        key = (output.url, output.database, output.token)
        if self._store is None or self._store[0] != key:
            self._store = (key, InfluxV3MetricStore(output))
        return self._store[1]

    def list_metrics(self) -> list[MetricInfo]:
        """The catalog, each metric with whether it is collected now: a client shows nothing of what is not."""
        collected = self.registry.collected_metrics() if self.registry is not None else set()
        return [
            MetricInfo(
                **definition.model_dump(),
                query_labels=self.catalog.labels_of(definition),
                collected=self.catalog.is_collected(definition, collected),
            )
            for definition in self.catalog
        ]

    async def label_values(
        self,
        label: str,
        metric: str,
        start: str | None = None,
        filter: dict[str, list[str]] | None = None,
        scope: set[int] | None = None,
    ) -> LabelValues:
        """The values a label of a metric has had in the window, the last 24 hours by default."""
        definition = self.catalog.get(metric)
        if definition is None:
            raise HTTPException(status_code=422, detail=f"there is no metric {metric!r}")
        problems = self.catalog.label_problems(definition, [label], filter or {})
        if problems:
            raise HTTPException(status_code=422, detail="; ".join(problems))
        query = MetricQuery(metric=metric, start=start or self.LABEL_WINDOW, filter=filter or {})
        run = QueryRun(self.catalog, self.store(), query, NodeInterfaceNaming(self.node_instances), scope)
        try:
            values = await self.values_of(run, label)
        except StoreError as e:
            raise HTTPException(status_code=502, detail={"code": self.UNAVAILABLE, "message": str(e)}) from e
        return LabelValues(label=label, values=sorted(values, key=int) if label in NUMERIC_LABELS else sorted(values))

    @staticmethod
    async def values_of(run: QueryRun, label: str) -> set[str]:
        filter = run.scoped_filter()
        if filter is None:
            return set()
        window = Window(run.query, run.now)
        any_of = await run.identity_filter(filter, window)
        table = run.table_of(run.definition)
        if label in INTERFACE_IDENTITY:
            rows = any_of
            if rows is None:
                rows = await run.store.label_values(table, INTERFACE_KEY, window.start, window.end, filter)
            return {run.identity_labels(await run.identity(row)).get(label) for row in rows} - {None}
        if any_of is None:
            rows = await run.store.label_values(table, [label], window.start, window.end, filter)
            return {row[label] for row in rows}
        allowed = {(row["node_id"], row[INTERFACE_NAME]) for row in any_of}
        rows = await run.store.label_values(table, [label, *INTERFACE_KEY], window.start, window.end, filter)
        return {row[label] for row in rows if (row["node_id"], row[INTERFACE_NAME]) in allowed}

    async def query(self, request: MetricsQueryRequest, scope: set[int] | None = None) -> MetricsQueryResponse:
        """Every query of the batch, answered at once and in order; one that fails says why in its `error`."""
        store = self.store()
        naming = NodeInterfaceNaming(self.node_instances)
        results = await asyncio.gather(*(self.answer(store, query, naming, scope) for query in request.queries))
        return MetricsQueryResponse(results=list(results))

    async def answer(self, store: MetricStore, query: MetricQuery, naming: NodeInterfaceNaming, scope) -> MetricResult:
        problems = self.catalog.problems(query)
        if problems:
            return MetricResult(metric=query.metric, error="; ".join(problems), error_code="invalid")
        unit = self.catalog.unit_of(self.catalog.get(query.metric), query)
        try:
            return await QueryRun(self.catalog, store, query, naming, scope).answer()
        except StoreError as e:
            return MetricResult(metric=query.metric, unit=unit, error=str(e), error_code=self.UNAVAILABLE)
        except ValueError as e:
            return MetricResult(metric=query.metric, unit=unit, error=str(e), error_code="invalid")
        except Exception as e:
            logger.exception(f"The query of {query.metric} failed")
            return MetricResult(metric=query.metric, error=f"the query failed: {e}", error_code="failed")
