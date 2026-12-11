"""Metrics: time series that ACEX's telemetry collects, asked for in ACEX's terms rather than the store's.

A metric is defined once in the catalog (`acex_devkit.metrics.MetricCatalog`), without its source. A query names a
metric, a window, filters on its labels and how to fold its series; an answer is the series, in columns.
"""

import re
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

#: A length of time: a number and a unit, `30s`, `5m`, `1h`, `7d`, `2w`.
DURATION = re.compile(r"^\d+[smhdw]$")
#: A point in time relative to now, `-1h`, or `now`. Anything else must be an ISO 8601 time.
RELATIVE = re.compile(r"^(now|-\d+[smhdw])$")


class MetricKind(StrEnum):
    gauge = "gauge"
    counter = "counter"
    #: A value from a fixed set, decoded by the definition's `states`.
    state = "state"


class Utilization(BaseModel):
    """A share of capacity in percent: the rate of a counter of bytes against a speed in Mbit/s."""

    counter: str
    speed: str


class MetricDefinition(BaseModel):
    name: str
    unit: str | None = None
    kind: MetricKind
    #: The labels of this metric beyond the ones every metric has.
    labels: list[str] = []
    #: A metric of an interface: it has the interface by its name and by ACEX's identity of it.
    interface: bool = False
    #: For a state: what each value stands for.
    states: dict[int, str] = {}
    description: str
    #: Set for a metric the server computes from others instead of reading it.
    derivation: Utilization | None = None
    #: Set for a metric each telemetry agent sums up per node from the metrics named, as it collects them: nothing
    #: binds it, and it is written wherever one of them is collected.
    summary_of: list[str] = []

    @property
    def bound(self) -> bool:
        """Whether it is read from a device through a binding, rather than derived or summed up."""
        return self.derivation is None and not self.summary_of


class MetricInfo(MetricDefinition):
    """A metric as the catalog endpoint lists it."""

    #: Whether some telemetry agent collects it now; for a summed up or derived metric, what it comes from.
    collected: bool = False

    #: Every label a query of the metric may filter or group on: the common ones, the interface's, its own.
    query_labels: list[str]


class LabelValues(BaseModel):
    label: str
    values: list[str]


class QueryMode(StrEnum):
    #: Series over the window, a point per step.
    range = "range"
    #: One value per series, aggregated over the whole window.
    instant = "instant"


class Aggregate(StrEnum):
    mean = "mean"
    min = "min"
    max = "max"
    sum = "sum"
    count = "count"
    last = "last"
    p95 = "p95"


class Transform(StrEnum):
    """What a counter is read as. A counter's own value counts from when the device last started, so a query of one
    always takes a transform. A drop between two points is a restart: the count starts again from zero."""

    #: Per second.
    rate = "rate"
    #: How much it grew in each step, or over the window of an instant query.
    increase = "increase"


class SeriesPart(StrEnum):
    points = "points"
    stats = "stats"


class MetricQuery(BaseModel):
    """One question about one metric.

    A query aggregates twice: within each series and step (`aggregate`), then across the series that `group_by`
    folds into one (`series_aggregate`). Without `group_by` every matching series is folded into one. "Total
    bandwidth in a region" is `aggregate: mean, series_aggregate: sum`.
    """

    metric: str
    mode: QueryMode = QueryMode.range
    start: str = "-1h"
    end: str = "now"
    #: Values of one label: any of them. Several labels: all of them.
    filter: dict[str, list[str]] = {}
    group_by: list[str] = []
    aggregate: Aggregate = Aggregate.mean
    series_aggregate: Aggregate = Aggregate.mean
    transform: Transform | None = None
    #: `bits` reads a metric counted in bytes as bits. The stored values stay bytes.
    unit: Literal["bits"] | None = None
    #: The width of a step; None lets the server choose it from `max_points`.
    step: str | None = None
    max_points: int = Field(300, ge=1, le=5000)
    #: Instant only: the series with the highest values first, `limit` of them.
    order_by: str | None = Field(None, pattern="^-?value$")
    limit: int | None = Field(None, ge=1)
    include: set[SeriesPart] = {SeriesPart.points}
    #: The same window this long ago, to compare statistics with, e.g. `7d`.
    compare_offset: str | None = None

    @field_validator("start", "end")
    @classmethod
    def _a_time(cls, value: str) -> str:
        if RELATIVE.match(value):
            return value
        try:
            datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("a time is `now`, relative such as `-1h`, or ISO 8601") from None
        return value

    @field_validator("step", "compare_offset")
    @classmethod
    def _a_duration(cls, value: str | None) -> str | None:
        if value is not None and not DURATION.match(value):
            raise ValueError("a duration is a number and a unit, such as `30s`, `5m`, `1h` or `7d`")
        return value

    @model_validator(mode="after")
    def _top_n_is_instant(self):
        if (self.order_by or self.limit) and self.mode is not QueryMode.instant:
            raise ValueError("order_by and limit rank the values of an instant query")
        return self


class MetricsQueryRequest(BaseModel):
    queries: list[MetricQuery] = Field(min_length=1, max_length=50)


class SeriesStats(BaseModel):
    count: int
    min: float
    max: float
    mean: float
    p95: float
    stddev: float
    #: The trend, in the metric's unit per hour.
    slope: float


class Series(BaseModel):
    labels: dict[str, str]
    #: Epoch milliseconds, one for each of `values`.
    timestamps: list[int] = []
    #: None where there was nothing to aggregate.
    values: list[float | None] = []
    #: An instant query's value.
    value: float | None = None
    stats: SeriesStats | None = None
    baseline: SeriesStats | None = None
    #: How far the mean is from the baseline's, in its standard deviations.
    deviation: float | None = None


class MetricResult(BaseModel):
    metric: str
    unit: str | None = None
    #: The step used.
    step: str | None = None
    series: list[Series] = []
    #: More series matched than the server answers with.
    truncated: bool = False
    #: Why this query has no answer; the others in the batch still have theirs.
    error: str | None = None
    #: What kind of failure: `invalid` for a query the catalog cannot answer, `unavailable` when the store did not
    #: answer, which asking again later may change.
    error_code: Literal["invalid", "unavailable", "failed"] | None = None


class MetricsQueryResponse(BaseModel):
    results: list[MetricResult]
