"""The InfluxDB 3 store: the SQL it writes for a query, and how it talks to InfluxDB.

The SQL was also run against DataFusion, InfluxDB 3's engine, with known data; these tests keep its shape.
"""

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
from acex.metrics.store import InfluxSql, InfluxV3MetricStore, StoreError, StoreQuery
from acex.settings.influxdb import InfluxDBOutput
from acex_devkit.models.metrics import Aggregate, Transform

START = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
END = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
COLUMNS = {"time", "node_id", "node", "site", "region", "interface", "telemetry_agent", "source", "in_octets"}
SERIES = ["node_id", "node", "site", "availability_zone", "region", "telemetry_agent", "interface"]


def sql(**fields) -> str:
    query = StoreQuery(table="interface", field="in_octets", series_labels=SERIES, start=START, end=END, **fields)
    return InfluxSql(query, COLUMNS, 600).statement()


class Influx:
    """InfluxDB's query endpoint, answering from a list of tables and columns and recording what it was asked."""

    def __init__(self, columns: dict[str, set[str]], rows: list[dict] | None = None, status: int = 200):
        self.columns, self.rows, self.status = columns, rows or [], status
        self.asked: list[str] = []
        self.headers: list[httpx.Headers] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append(body["q"])
        self.headers.append(request.headers)
        if self.status >= 400:
            return httpx.Response(self.status, text="error while planning query")
        if "information_schema" in body["q"]:
            rows = [{"table_name": t, "column_name": c} for t, cs in self.columns.items() for c in cs]
            return httpx.Response(200, json=rows)
        return httpx.Response(200, json=self.rows)

    def store(self, token: str | None = "secret") -> InfluxV3MetricStore:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        return InfluxV3MetricStore(InfluxDBOutput(url="http://influx:8181/", database="acex", token=token), client)


def test_a_gauge_is_aggregated_per_series_and_step_then_folded_per_group():
    statement = sql(step=60, group_by=["site"], aggregate=Aggregate.max, series_aggregate=Aggregate.sum)

    assert "date_bin(INTERVAL '60 seconds', time, '1970-01-01T00:00:00Z'::TIMESTAMP)" in statement
    assert 'GROUP BY bucket, "node_id", "node", "site", "region", "telemetry_agent", "interface"' in statement
    assert "max(v) AS v" in statement and "sum(v) AS value" in statement
    assert 'FROM steps GROUP BY bucket, "site" ORDER BY "site", ts' in statement
    assert '"availability_zone"' not in statement  # never written, so no column to group on


def test_a_rate_is_the_increase_over_the_seconds_between_two_points_and_a_drop_is_a_restart():
    statement = sql(step=300, transform=Transform.rate)

    assert 'LAG(CAST("in_octets" AS DOUBLE)) OVER (PARTITION BY "node_id"' in statement
    assert "CASE WHEN x >= prev THEN x - prev ELSE x END" in statement
    assert "/ (date_part('epoch', time) - date_part('epoch', prev_time))" in statement
    # The previous point is looked for before the window, so the first step is whole.
    assert "time >= '2026-12-10T08:00:00.000000Z'::TIMESTAMP - INTERVAL '600 seconds'" in statement


def test_an_increase_is_summed_per_step_whatever_the_aggregate():
    assert "sum(v) AS v" in sql(step=300, transform=Transform.increase, aggregate=Aggregate.max)


def test_filters_are_literals_and_an_empty_any_of_matches_nothing():
    statement = sql(filter={"site": ["O'Hare", "HQ"]}, any_of=[{"node_id": "1", "interface": "Gi1/0/1"}])

    assert "\"site\" IN ('O''Hare', 'HQ')" in statement
    assert "((\"node_id\" = '1' AND \"interface\" = 'Gi1/0/1'))" in statement
    assert "FALSE" in sql(any_of=[])


def test_the_last_value_is_the_newest_and_top_n_ranks_the_groups():
    statement = sql(aggregate=Aggregate.last, group_by=["node"], descending=True, limit=5)

    assert "last_value(v ORDER BY time)" in statement
    assert "ORDER BY value DESC NULLS LAST LIMIT 5" in statement


def test_a_query_reads_one_row_more_than_it_may_answer():
    assert sql(step=60, max_rows=1000).endswith("LIMIT 1001")


def test_the_store_asks_influxdb_with_the_token_and_reads_rows():
    influx = Influx({"interface": COLUMNS}, rows=[{"ts": 1, "site": "HQ", "value": 2.5}])
    query = StoreQuery("interface", "in_octets", SERIES, START, END, step=60, group_by=["site"])

    rows = asyncio.run(influx.store().query(query))

    assert [(r.labels, r.timestamp, r.value) for r in rows] == [({"site": "HQ"}, 1, 2.5)]
    assert influx.headers[-1]["authorization"] == "Bearer secret"


def test_nothing_is_asked_of_a_table_field_or_tag_that_was_never_written():
    influx = Influx({"interface": COLUMNS})
    store = influx.store()

    assert asyncio.run(store.query(StoreQuery("system", "uptime", ["node_id"], START, END))) == []
    assert asyncio.run(store.query(StoreQuery("interface", "out_octets", SERIES, START, END))) == []
    zone = StoreQuery("interface", "in_octets", SERIES, START, END, filter={"availability_zone": ["a"]})
    assert asyncio.run(store.query(zone)) == []
    assert len(influx.asked) == 1  # the columns, read once


def test_a_refusal_or_an_unreachable_influxdb_is_a_store_error():
    with pytest.raises(StoreError, match="refused the query"):
        asyncio.run(Influx({}, status=400).store().columns())


def test_label_values_are_the_distinct_combinations_in_the_window():
    influx = Influx({"interface": COLUMNS}, rows=[{"node_id": "1", "interface": "Gi1/0/1"}])

    rows = asyncio.run(influx.store().label_values("interface", ["node_id", "interface"], START, END, {"site": ["HQ"]}))

    assert rows == [{"node_id": "1", "interface": "Gi1/0/1"}]
    assert 'SELECT DISTINCT "node_id", "interface" FROM "interface"' in influx.asked[-1]
    assert "\"site\" IN ('HQ')" in influx.asked[-1]
