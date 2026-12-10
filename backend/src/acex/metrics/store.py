"""Where metrics are read from: a store answers a query of the canonical schema, whatever it keeps them in.

The schema is the contract with collecting: the measurement (table) is the metric's domain, the field (column) the
rest of its name, and the labels are tags. A store knows nothing of the catalog beyond that.
"""

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

import httpx
from acex.settings.influxdb import InfluxDBOutput
from acex_devkit.models.metrics import Aggregate, Transform

logger = logging.getLogger("acex.metrics")


class StoreError(Exception):
    """The store could not answer: it is unreachable or refused the query."""


@dataclass(frozen=True)
class StoreQuery:
    """One query of one metric, in the store's terms.

    Each series (the values of one combination of `series_labels`) is aggregated per step with `aggregate`, then the
    series of each group of `group_by` are folded with `series_aggregate`. Without `step` the whole window is one
    step. A counter is read through `transform`, from the difference to its previous point.
    """

    table: str
    field: str
    series_labels: list[str]
    start: datetime
    end: datetime
    step: int | None = None
    #: Values of one label: any of them. Several labels: all of them.
    filter: dict[str, list[str]] = field(default_factory=dict)
    #: When set, a row must have the labels of one of these: how interfaces asked for by identity are narrowed.
    any_of: list[dict[str, str]] | None = None
    group_by: list[str] = field(default_factory=list)
    aggregate: Aggregate = Aggregate.mean
    series_aggregate: Aggregate = Aggregate.mean
    transform: Transform | None = None
    #: Ranks the groups by value, highest first when True, and keeps `limit` of them.
    descending: bool | None = None
    limit: int | None = None
    #: At most this many rows are read; a store answers one more to tell that there were more.
    max_rows: int = 300_000


@dataclass(frozen=True)
class StoreRow:
    labels: dict[str, str]
    #: The start of the step, epoch milliseconds; None for a query without steps.
    timestamp: int | None
    value: float | None


class MetricStore(ABC):
    @abstractmethod
    async def query(self, query: StoreQuery) -> list[StoreRow]:
        """The rows of a query, ordered by group and time."""

    @abstractmethod
    async def label_values(
        self, table: str, labels: list[str], start: datetime, end: datetime, filter: dict[str, list[str]]
    ) -> list[dict[str, str]]:
        """The combinations of the labels that rows of the table have in the window."""


class InfluxV3MetricStore(MetricStore):
    """InfluxDB 3, read with SQL over its HTTP API (`/api/v3/query_sql`)."""

    #: How long the columns of the tables are remembered: a label that has never been written is no column yet.
    COLUMNS_TTL = 60.0
    #: A counter's previous point is looked for this far before the window, at least.
    LOOKBACK = 600
    TIMEOUT = 30.0
    SQL_AGGREGATES = {
        Aggregate.mean: "avg({x})",
        Aggregate.min: "min({x})",
        Aggregate.max: "max({x})",
        Aggregate.sum: "sum({x})",
        Aggregate.count: "count({x})",
        Aggregate.last: "last_value({x} ORDER BY {t})",
        Aggregate.p95: "approx_percentile_cont({x}, 0.95)",
    }

    def __init__(self, output: InfluxDBOutput, client: httpx.AsyncClient | None = None):
        self.url = output.url.rstrip("/")
        self.database = output.database
        self.token = output.token
        self.client = client
        self._columns: dict[str, set[str]] = {}
        self._columns_read = 0.0

    async def query(self, query: StoreQuery) -> list[StoreRow]:
        columns = (await self.columns()).get(query.table)
        if not columns or query.field not in columns:
            return []
        if any(values and label not in columns for label, values in query.filter.items()):
            return []
        sql = InfluxSql(query, columns, self.LOOKBACK).statement()
        rows = await self.sql(sql)
        groups = query.group_by
        return [
            StoreRow(
                labels={label: InfluxV3MetricStore.text(row.get(label)) for label in groups},
                timestamp=int(row["ts"]) if query.step and row.get("ts") is not None else None,
                value=float(row["value"]) if row.get("value") is not None else None,
            )
            for row in rows
        ]

    async def label_values(
        self, table: str, labels: list[str], start: datetime, end: datetime, filter: dict[str, list[str]]
    ) -> list[dict[str, str]]:
        columns = (await self.columns()).get(table)
        if not columns or any(label not in columns for label in labels):
            return []
        if any(values and label not in columns for label, values in filter.items()):
            return []
        where = InfluxSql.where(start, end, filter, None)
        names = ", ".join(InfluxSql.ident(label) for label in labels)
        not_null = " AND ".join(f"{InfluxSql.ident(label)} IS NOT NULL" for label in labels)
        rows = await self.sql(
            f"SELECT DISTINCT {names} FROM {InfluxSql.ident(table)} WHERE {where} AND {not_null} "
            f"ORDER BY {names} LIMIT 10000"
        )
        return [{label: InfluxV3MetricStore.text(row.get(label)) for label in labels} for row in rows]

    async def columns(self) -> dict[str, set[str]]:
        """The columns of each table of the database."""
        if time.monotonic() - self._columns_read > self.COLUMNS_TTL:
            rows = await self.sql(
                "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'iox'"
            )
            columns: dict[str, set[str]] = {}
            for row in rows:
                columns.setdefault(row["table_name"], set()).add(row["column_name"])
            self._columns, self._columns_read = columns, time.monotonic()
        return self._columns

    @staticmethod
    def text(value) -> str:
        return "" if value is None else str(value)

    async def sql(self, statement: str) -> list[dict]:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        body = {"db": self.database, "q": statement, "format": "json"}
        try:
            if self.client is not None:
                response = await self.client.post(f"{self.url}/api/v3/query_sql", json=body, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=self.TIMEOUT) as client:
                    response = await client.post(f"{self.url}/api/v3/query_sql", json=body, headers=headers)
        except httpx.HTTPError as e:
            raise StoreError(f"InfluxDB at {self.url} could not be reached: {e}") from e
        if response.status_code >= 400:
            logger.warning(f"InfluxDB refused a query ({response.status_code}): {response.text[:500]}")
            raise StoreError(f"InfluxDB refused the query ({response.status_code}): {response.text[:200]}")
        return response.json() if response.content else []


class InfluxSql:
    """The SQL of a `StoreQuery` for InfluxDB 3: `date_bin` for steps, a CTE for each level of aggregation."""

    def __init__(self, query: StoreQuery, columns: set[str], lookback: int):
        self.q = query
        self.lookback = lookback
        #: The labels that are columns: a label that was never written has no column, and no value to group on.
        self.series = [label for label in query.series_labels if label in columns]
        self.groups = [label for label in query.group_by if label in columns]
        self.missing_groups = [label for label in query.group_by if label not in columns]

    def statement(self) -> str:
        q = self.q
        series = self._list(self.series)
        step = (
            f"date_bin(INTERVAL '{q.step} seconds', time, '1970-01-01T00:00:00Z'::TIMESTAMP)"
            if q.step
            else f"{InfluxSql.timestamp(q.start)}"
        )
        points = self._points()
        inner = InfluxV3MetricStore.SQL_AGGREGATES[q.aggregate].format(x="v", t="time")
        if q.transform is Transform.increase:
            inner = "sum(v)"
        outer = InfluxV3MetricStore.SQL_AGGREGATES[q.series_aggregate].format(x="v", t="t")
        groups = self._list(self.groups)
        missing = "".join(f", CAST(NULL AS VARCHAR) AS {InfluxSql.ident(label)}" for label in self.missing_groups)
        order = (
            f"value {'DESC' if q.descending else 'ASC'} NULLS LAST"
            if q.descending is not None
            else ", ".join([*(InfluxSql.ident(g) for g in self.groups), "ts"])
        )
        limit = q.limit if q.descending is not None and q.limit else q.max_rows + 1
        return (
            f"WITH points AS ({points}), "
            f"steps AS (SELECT {step} AS bucket{series}, max(time) AS t, {inner} AS v FROM points "
            f"GROUP BY bucket{series}) "
            f"SELECT CAST(date_part('epoch', bucket) * 1000 AS BIGINT) AS ts{groups}{missing}, {outer} AS value "
            f"FROM steps GROUP BY bucket{groups} ORDER BY {order} LIMIT {limit}"
        )

    def _points(self) -> str:
        """The values to aggregate, one row per point: the field itself, or for a counter its rate or increase."""
        q = self.q
        series = self._list(self.series)
        column = InfluxSql.ident(q.field)
        if q.transform is None:
            where = self.where(q.start, q.end, q.filter, q.any_of)
            return (
                f"SELECT time{series}, CAST({column} AS DOUBLE) AS v FROM {InfluxSql.ident(q.table)} "
                f"WHERE {where} AND {column} IS NOT NULL"
            )
        lookback = max(self.lookback, 2 * (q.step or 0))
        where = self.where(q.start, q.end, q.filter, q.any_of, lookback)
        partition = f"PARTITION BY {', '.join(InfluxSql.ident(s) for s in self.series)} " if self.series else ""
        window = f"OVER ({partition}ORDER BY time)"
        raw = (
            f"SELECT time{series}, CAST({column} AS DOUBLE) AS x, LAG(CAST({column} AS DOUBLE)) {window} AS prev, "
            f"LAG(time) {window} AS prev_time FROM {InfluxSql.ident(q.table)} WHERE {where} AND {column} IS NOT NULL"
        )
        # A count lower than the one before is a restart: the counter started again from zero.
        increase = "CASE WHEN x >= prev THEN x - prev ELSE x END"
        seconds = "(date_part('epoch', time) - date_part('epoch', prev_time))"
        value = f"({increase}) / {seconds}" if q.transform is Transform.rate else increase
        return (
            f"SELECT time{series}, {value} AS v FROM ({raw}) AS raw "
            f"WHERE prev IS NOT NULL AND time >= {InfluxSql.timestamp(q.start)} AND {seconds} > 0"
        )

    @staticmethod
    def where(
        start: datetime,
        end: datetime,
        filter: dict[str, list[str]],
        any_of: list[dict[str, str]] | None,
        lookback: int = 0,
    ) -> str:
        since = (
            f"{InfluxSql.timestamp(start)} - INTERVAL '{lookback} seconds'" if lookback else InfluxSql.timestamp(start)
        )
        clauses = [f"time >= {since}", f"time < {InfluxSql.timestamp(end)}"]
        clauses += [
            f"{InfluxSql.ident(label)} IN ({', '.join(InfluxSql.literal(v) for v in values)})"
            for label, values in filter.items()
            if values
        ]
        if any_of is not None:
            alternatives = [
                "("
                + " AND ".join(
                    f"{InfluxSql.ident(label)} = {InfluxSql.literal(value)}" for label, value in labels.items()
                )
                + ")"
                for labels in any_of
            ]
            clauses.append("(" + " OR ".join(alternatives) + ")" if alternatives else "FALSE")
        return " AND ".join(clauses)

    @staticmethod
    def _list(labels: list[str]) -> str:
        return "".join(f", {InfluxSql.ident(label)}" for label in labels)

    @staticmethod
    def ident(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    @staticmethod
    def literal(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    @staticmethod
    def timestamp(moment: datetime) -> str:
        return f"'{moment.strftime('%Y-%m-%dT%H:%M:%S.%fZ')}'::TIMESTAMP"
