"""
The generated Grafana dashboards: one per domain of the metric catalog, of the metrics that are collected.

A dashboard declares its panels by metric and view. Each panel is built from its metric's definition: a counter is
shown as a rate, a state as the worst value of a bucket under the catalog's names for its values, and a metric of an
interface or with labels as a series of each. A panel appears only when a component of a capability some telemetry
agent is granted writes its metric, and a dashboard none of whose metrics is collected is not offered: every panel
would say "No data". When a binding for a metric is added, its panels appear without a change here.
"""

from dataclasses import dataclass
from enum import StrEnum

from acex.observability.components.base import TelemetryComponent
from acex.observability.renderers.grafana.builder import (
    bargauge_panel,
    grid_pos,
    influxql_target,
    make_dashboard,
    query_variable,
    stat_panel,
    state_timeline_panel,
    timeseries_panel,
)
from acex_devkit.metrics import INTERFACE_NAME, MetricCatalog
from acex_devkit.models.metrics import MetricDefinition, MetricKind

CATALOG = MetricCatalog()

# Threshold steps for packet loss in percent.
LOSS_THRESHOLDS = [
    {"color": "green", "value": None},
    {"color": "yellow", "value": 1},
    {"color": "orange", "value": 25},
    {"color": "red", "value": 75},
]

# Threshold steps for round-trip latency in ms.
LATENCY_THRESHOLDS = [
    {"color": "green", "value": None},
    {"color": "yellow", "value": 50},
    {"color": "orange", "value": 150},
    {"color": "red", "value": 500},
]

# Threshold steps for uptime in seconds: a short uptime means the device restarted lately.
UPTIME_THRESHOLDS = [
    {"color": "red", "value": None},
    {"color": "orange", "value": 3600},
    {"color": "yellow", "value": 86400},
    {"color": "green", "value": 604800},
]

# Threshold steps for a share of capacity in use, in percent.
LOAD_THRESHOLDS = [
    {"color": "green", "value": None},
    {"color": "yellow", "value": 70},
    {"color": "red", "value": 90},
]

# Threshold steps for the number of samples that arrived in a bucket.
SAMPLES_THRESHOLDS = [
    {"color": "red", "value": None},
    {"color": "green", "value": 1},
]

#: The thresholds a metric is coloured by, where it has some.
THRESHOLDS = {
    "reachability.latency": LATENCY_THRESHOLDS,
    "reachability.jitter": LATENCY_THRESHOLDS,
    "reachability.packet_loss": LOSS_THRESHOLDS,
    "system.uptime": UPTIME_THRESHOLDS,
    "system.cpu_utilization": LOAD_THRESHOLDS,
}

#: The colour of each of the catalog's states.
STATE_COLORS = {
    "ok": "green",
    "up": "green",
    "testing": "blue",
    "dormant": "blue",
    "unknown": "purple",
    "warning": "yellow",
    "critical": "orange",
    "failed": "red",
    "down": "red",
    "lower_layer_down": "red",
    "not_present": "transparent",
}

#: The Grafana unit of each of the catalog's units.
UNITS = {"ms": "ms", "percent": "percent", "s": "s", "bytes": "bytes", "Mbit/s": "Mbits"}
#: The Grafana unit of a counter's rate per second, by the unit of what it counts.
RATE_UNITS = {"bytes": "bps", "packets": "pps", "errors": "pps"}
#: A counter of bytes is shown in bits per second, as speeds are.
BITS_PER_BYTE = 8

#: The labels a dashboard selects series by, in the order they narrow each other, with their names on the dashboard.
VARIABLES = {
    "region": "Region",
    "availability_zone": "Availability zone",
    "site": "Site",
    "node": "Node",
    INTERFACE_NAME: "Interface",
    "telemetry_agent": "Agent",
}
#: The labels a node's values have only where the node has them.
PLACES = ["region", "availability_zone", "site"]


class View(StrEnum):
    #: A line per series over time.
    series = "series"
    #: A line per site over time, the mean of its nodes.
    by_site = "by_site"
    #: The ten series with the highest mean over the range.
    top = "top"
    #: A bar per series: its latest value.
    latest = "latest"
    #: Each series over time, coloured by its state or by the metric's thresholds.
    timeline = "timeline"
    #: The samples that arrived per node in each five-minute bucket: when a node was not polled.
    samples = "samples"
    #: One number: the mean over the range, or with `fold` min or max, the extreme of each series' latest value.
    stat = "stat"
    #: One number: the series with a value within `window`, of those whose latest value passes `condition`.
    count = "count"


@dataclass(frozen=True)
class Panel:
    metric: str
    view: View
    title: str
    #: What the panel shows; the metric's own description if not given.
    description: str | None = None
    fold: str = "mean"
    window: str = "5m"
    condition: str | None = None


@dataclass(frozen=True)
class Row:
    height: int
    #: Shared evenly across the width, of those whose metric is collected.
    panels: tuple[Panel, ...]


class Collected:
    """What the telemetry agents collect, as far as the dashboards go: per metric the nodes it is collected for, and
    the labels the values are written with."""

    def __init__(self, components: list[TelemetryComponent]):
        self.nodes: dict[str, set[int]] = {}
        self.labels: set[str] = set()
        for component in components:
            for metric in component.metrics():
                self.nodes.setdefault(metric, set()).add(component.target_node())
                self.labels |= set(component.tags())


class MetricQueries:
    """The InfluxQL of one metric's panels, of the series that `selection` selects."""

    def __init__(self, definition: MetricDefinition, selection: str):
        self.definition = definition
        self.measurement, self.field = definition.name.split(".", 1)
        self.selection = selection
        #: The labels that tell one series of the metric from another.
        self.series_labels = ["node", *([INTERFACE_NAME] if definition.interface else []), *definition.labels]

    @property
    def alias(self) -> str:
        return " ".join(f"$tag_{label}" for label in self.series_labels)

    def value(self) -> str:
        """The value of a bucket: a gauge's mean, a counter's rate per second, a state's worst."""
        field = f'"{self.field}"'
        if self.definition.kind is MetricKind.counter:
            rate = f"non_negative_derivative(last({field}), 1s)"  # a drop is a restart, not a negative rate
            return f"{rate} * {BITS_PER_BYTE}" if self.definition.unit == "bytes" else rate
        return f"max({field})" if self.definition.kind is MetricKind.state else f"mean({field})"

    def series(self, labels: list[str] | None = None) -> str:
        return (
            f"SELECT {self.value()} {self._source()} "
            f"GROUP BY time($__interval), {self._group(labels or self.series_labels)} fill(null)"
        )

    def samples(self) -> str:
        return f'SELECT count("{self.field}") {self._source()} GROUP BY time($__interval), "node" fill(0)'

    def latest(self, time: str = "$timeFilter") -> str:
        return f'SELECT last("{self.field}") AS "v" {self._source(time)} GROUP BY {self._group(self.series_labels)}'

    def stat(self, fold: str) -> str:
        if fold != "mean":
            return f'SELECT {fold}("v") FROM ({self.latest()})'
        buckets = (
            f'SELECT {self.value()} AS "v" {self._source()} '
            f"GROUP BY time($__interval), {self._group(self.series_labels)}"
        )
        return f'SELECT mean("v") FROM ({buckets})'

    def count(self, window: str, condition: str | None) -> str:
        query = f'SELECT count("v") FROM ({self.latest(f"time > now() - {window}")})'
        return f'{query} WHERE "v" {condition}' if condition else query

    def _source(self, time: str = "$timeFilter") -> str:
        return f'FROM "{self.measurement}" WHERE {time} AND {self.selection}'

    @staticmethod
    def _group(labels: list[str]) -> str:
        return ", ".join(f'"{label}"' for label in labels)


@dataclass(frozen=True)
class DomainDashboard:
    uid: str
    title: str
    domain: str
    description: str
    rows: tuple[Row, ...]

    #: The smallest bucket: a polling interval, so that a bucket between two samples is not empty.
    MIN_INTERVAL = "1m"

    def metrics(self) -> list[str]:
        return sorted({panel.metric for row in self.rows for panel in row.panels})

    def collects(self, collected: Collected) -> bool:
        return any(metric in collected.nodes for metric in self.metrics())

    def render(self, collected: Collected) -> dict | None:
        """The dashboard of the metrics that are collected; None when none is."""
        shown = [[p for p in row.panels if p.metric in collected.nodes] for row in self.rows]
        if not any(shown):
            return None
        names = self.variables(collected, [p for panels in shown for p in panels])
        selection = " AND ".join(f'"{name}" =~ /^(${name})$/' for name in names)
        built, y = [], 0
        for row, panels in zip(self.rows, shown, strict=True):
            width = 24 // len(panels) if panels else 0
            for i, panel in enumerate(panels):
                grid = grid_pos(i * width, y, width, row.height)
                built.append(self.panel(panel, len(built) + 1, grid, selection))
            y += row.height if panels else 0
        nodes = set().union(*(collected.nodes[p.metric] for panels in shown for p in panels))
        return make_dashboard(
            uid=self.uid,
            title=self.title,
            description=(
                f"{self.description} Generated by ACEX from what its telemetry agents collect: {len(nodes)} node(s)."
            ),
            panels=built,
            tags=["acex", self.domain],
            templating=self.templating(names),
        )

    def variables(self, collected: Collected, panels: list[Panel]) -> list[str]:
        """The labels the dashboard selects by: the places the nodes have, the interface where a panel is of one."""
        interface = any(CATALOG.get(p.metric).interface for p in panels)
        return [
            name
            for name in VARIABLES
            if (name not in PLACES or name in collected.labels) and (name != INTERFACE_NAME or interface)
        ]

    def templating(self, names: list[str]) -> list[dict]:
        variables = []
        for i, name in enumerate(names):
            # A node without the tag would give an empty choice.
            where = " AND ".join([f"\"{name}\" != ''", *(f'"{n}" =~ /^(${n})$/' for n in names[:i])])
            query = f'SHOW TAG VALUES FROM "{self.domain}" WITH KEY = "{name}" WHERE {where}'
            variable = query_variable(name=name, label=VARIABLES[name], query=query, refresh=2)
            # "All" matches a value that is missing as well: a node in no region has no tag `region`.
            variable["allValue"] = ".*"
            variables.append(variable)
        return variables

    def panel(self, panel: Panel, panel_id: int, grid: dict, selection: str) -> dict:
        definition = CATALOG.get(panel.metric)
        queries = MetricQueries(definition, selection)
        unit = (RATE_UNITS if definition.kind is MetricKind.counter else UNITS).get(definition.unit, "short")
        thresholds = THRESHOLDS.get(panel.metric)
        description = panel.description or definition.description
        each = [influxql_target(queries.series(), alias=queries.alias)]
        match panel.view:
            case View.series:
                built = timeseries_panel(panel_id, panel.title, each, grid, unit=unit, description=description)
            case View.by_site:
                by_site = [influxql_target(queries.series(["site"]), alias="$tag_site")]
                built = timeseries_panel(panel_id, panel.title, by_site, grid, unit=unit, description=description)
            case View.top:
                built = bargauge_panel(
                    panel_id, panel.title, each, grid, unit=unit, thresholds=thresholds, description=description
                )
            case View.latest:
                latest = [influxql_target(queries.latest(), alias=queries.alias)]
                built = bargauge_panel(
                    panel_id,
                    panel.title,
                    latest,
                    grid,
                    unit=unit,
                    thresholds=thresholds,
                    limit=20,
                    description=description,
                )
            case View.timeline:
                built = state_timeline_panel(
                    panel_id, panel.title, each, grid, unit=unit, thresholds=thresholds, description=description
                )
            case View.samples:
                samples = [influxql_target(queries.samples(), alias="$tag_node")]
                built = state_timeline_panel(
                    panel_id,
                    panel.title,
                    samples,
                    grid,
                    thresholds=SAMPLES_THRESHOLDS,
                    min_interval="5m",
                    description=description,
                )
            case View.stat:
                stat = [influxql_target(queries.stat(panel.fold), result_format="table")]
                built = stat_panel(
                    panel_id, panel.title, stat, grid, unit=unit, thresholds=thresholds, description=description
                )
            case View.count:
                count = [influxql_target(queries.count(panel.window, panel.condition), result_format="table")]
                built = stat_panel(panel_id, panel.title, count, grid, description=description)
        built.setdefault("interval", self.MIN_INTERVAL)
        if definition.kind is MetricKind.state and panel.view not in (View.samples, View.count):
            built["fieldConfig"]["defaults"]["mappings"] = self.state_mappings(definition)
        return built

    @staticmethod
    def state_mappings(definition: MetricDefinition) -> list[dict]:
        """The catalog's name and a colour for each value of a state."""
        options = {
            str(value): {"text": state, "color": STATE_COLORS.get(state, "text"), "index": i}
            for i, (value, state) in enumerate(sorted(definition.states.items()))
        }
        return [{"type": "value", "options": options}]


LATENCY, JITTER, LOSS = "reachability.latency", "reachability.jitter", "reachability.packet_loss"
UPTIME, CPU = "system.uptime", "system.cpu_utilization"
FANS, PSUS = "hardware.fan_status", "hardware.psu_status"
OPER_STATUS = "interface.oper_status"
#: The value of the state `ok` of a component, and of `up` of an interface: a greater one is worse.
OK = UP = 1

REACHABILITY = DomainDashboard(
    uid="acex-reachability",
    title="ACEX — Reachability",
    domain="reachability",
    description="Latency, jitter and packet loss of pings to the nodes.",
    rows=(
        Row(
            4,
            (
                Panel(LOSS, View.count, "Nodes measured", "Nodes pinged in the last five minutes."),
                Panel(
                    LOSS,
                    View.count,
                    "Nodes responding",
                    "Nodes that answered in the last five minutes.",
                    condition="< 100",
                ),
                Panel(LATENCY, View.stat, "Mean latency"),
                Panel(LOSS, View.stat, "Mean packet loss"),
            ),
        ),
        Row(8, (Panel(LATENCY, View.series, "Latency"), Panel(JITTER, View.series, "Jitter"))),
        Row(8, (Panel(LOSS, View.series, "Packet loss"),)),
        Row(
            8,
            (
                Panel(LATENCY, View.by_site, "Latency by site", "Mean round-trip time per site: site-wide trouble."),
                Panel(LOSS, View.by_site, "Packet loss by site", "Mean packet loss per site."),
            ),
        ),
        Row(
            10,
            (
                Panel(LATENCY, View.top, "Top 10 — worst latency", "Nodes by mean round-trip time over the range."),
                Panel(LOSS, View.top, "Top 10 — worst packet loss", "Nodes by mean packet loss over the range."),
            ),
        ),
        Row(
            12,
            (
                Panel(
                    LOSS,
                    View.timeline,
                    "Reachability",
                    "Packet loss per node over time. Green is clean, yellow and orange degraded, red mostly or wholly "
                    "down.",
                ),
            ),
        ),
    ),
)

SYSTEM = DomainDashboard(
    uid="acex-system",
    title="ACEX — System",
    domain="system",
    description="How long the nodes have been up, and how busy their CPUs and memory are.",
    rows=(
        Row(
            4,
            (
                Panel(
                    UPTIME, View.count, "Nodes reporting (5 min)", "Nodes that sent a value in the last five minutes."
                ),
                Panel(
                    UPTIME,
                    View.count,
                    "Nodes seen (24 h)",
                    "Nodes that sent a value in the last day. Fewer reporting than seen means some stopped answering.",
                    window="24h",
                ),
                Panel(UPTIME, View.stat, "Shortest uptime", "The node that restarted most recently.", fold="min"),
                Panel(UPTIME, View.stat, "Longest uptime", fold="max"),
            ),
        ),
        Row(
            9,
            (
                Panel(
                    UPTIME,
                    View.latest,
                    "Uptime by node",
                    "How long each node has been up. Red: under an hour, orange: under a day, yellow: under a week.",
                ),
                Panel(UPTIME, View.series, "Uptime", "Uptime of each node. A drop to zero is a restart."),
            ),
        ),
        Row(8, (Panel(CPU, View.series, "CPU"), Panel(CPU, View.top, "Top 10 — busiest CPUs"))),
        Row(
            8,
            (
                Panel("system.memory_used", View.series, "Memory used"),
                Panel("system.memory_free", View.series, "Memory free"),
            ),
        ),
        Row(
            10,
            (
                Panel(
                    UPTIME,
                    View.samples,
                    "Samples received",
                    "Samples that arrived in each five-minute bucket per node. Green: the node answered; red: nothing "
                    "arrived, because the node did not answer or the telemetry agent is not running.",
                ),
            ),
        ),
    ),
)

HARDWARE = DomainDashboard(
    uid="acex-hardware",
    title="ACEX — Hardware",
    domain="hardware",
    description="The state of the nodes' fans and power supplies.",
    rows=(
        Row(
            4,
            (
                Panel(FANS, View.count, "Fans not ok", "Fans in a worse state than ok now.", condition=f"> {OK}"),
                Panel(
                    PSUS,
                    View.count,
                    "Power supplies not ok",
                    "Power supplies in a worse state than ok now.",
                    condition=f"> {OK}",
                ),
            ),
        ),
        Row(12, (Panel(FANS, View.timeline, "Fans"), Panel(PSUS, View.timeline, "Power supplies"))),
    ),
)

INTERFACES = DomainDashboard(
    uid="acex-interfaces",
    title="ACEX — Interfaces",
    domain="interface",
    description="Traffic, errors, discards and state of the nodes' interfaces.",
    rows=(
        Row(
            4,
            (
                Panel(
                    OPER_STATUS,
                    View.count,
                    "Interfaces up",
                    "Interfaces that can pass traffic now.",
                    condition=f"= {UP}",
                ),
                Panel(
                    OPER_STATUS,
                    View.count,
                    "Interfaces not up",
                    "Interfaces that cannot pass traffic now, disabled ones included.",
                    condition=f"> {UP}",
                ),
            ),
        ),
        Row(
            8,
            (
                Panel("interface.in_octets", View.series, "Traffic in"),
                Panel("interface.out_octets", View.series, "Traffic out"),
            ),
        ),
        Row(
            10,
            (
                Panel("interface.in_octets", View.top, "Top 10 — traffic in"),
                Panel("interface.out_octets", View.top, "Top 10 — traffic out"),
            ),
        ),
        Row(
            8,
            (
                Panel("interface.in_errors", View.series, "Errors in"),
                Panel("interface.out_errors", View.series, "Errors out"),
                Panel("interface.fcs_errors", View.series, "CRC errors"),
            ),
        ),
        Row(
            8,
            (
                Panel("interface.in_discards", View.series, "Discards in"),
                Panel("interface.out_discards", View.series, "Discards out"),
            ),
        ),
        Row(
            10,
            (
                Panel("interface.in_errors", View.top, "Top 10 — errors in"),
                Panel("interface.out_discards", View.top, "Top 10 — discards out"),
            ),
        ),
        Row(12, (Panel(OPER_STATUS, View.timeline, "Oper status"),)),
    ),
)

#: The dashboards by their UID, which is stable: Grafana knows a dashboard by it.
DASHBOARDS = {dashboard.uid: dashboard for dashboard in (REACHABILITY, SYSTEM, HARDWARE, INTERFACES)}
