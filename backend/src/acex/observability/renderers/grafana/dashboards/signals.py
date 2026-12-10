"""What the generated dashboards read, whether it is collected, and the SQL that reads it from InfluxDB 3.

A signal is a field of a measurement: a metric of the catalog that telemetry writes, a node's health that the
telemetry agents sum up as they collect, or what ACEX itself writes (compliance, changes of configuration). A panel of
a signal that nothing writes is left out, so that no panel says "No data" for good.
"""

from dataclasses import dataclass, field

from acex.observability.components.base import TelemetryComponent
from acex_devkit.metrics import INTERFACE_NAME, MetricCatalog
from acex_devkit.models.metrics import MetricKind

CATALOG = MetricCatalog()


@dataclass(frozen=True, eq=False)
class Signal:
    measurement: str
    field: str
    kind: MetricKind = MetricKind.gauge
    unit: str | None = None
    #: The labels that tell one series of a node from another.
    labels: tuple[str, ...] = ()
    states: dict[int, str] = field(default_factory=dict)
    #: The metrics whose collection gives it. None for what ACEX writes itself, which is always there.
    needs: frozenset[str] = frozenset()

    @classmethod
    def metric(cls, name: str) -> "Signal":
        definition = CATALOG.get(name)
        measurement, short = name.split(".", 1)
        labels = ((INTERFACE_NAME,) if definition.interface else ()) + tuple(definition.labels)
        return cls(
            measurement, short, definition.kind, definition.unit, labels, dict(definition.states), frozenset({name})
        )

    def present(self, collected: "Collected") -> bool:
        return not self.needs or bool(self.needs & collected.metrics)


class Signals:
    """Every signal a dashboard reads."""

    LATENCY = Signal.metric("reachability.latency")
    JITTER = Signal.metric("reachability.jitter")
    LOSS = Signal.metric("reachability.packet_loss")
    UPTIME = Signal.metric("system.uptime")
    CPU = Signal.metric("system.cpu_utilization")
    MEMORY_USED = Signal.metric("system.memory_used")
    MEMORY_FREE = Signal.metric("system.memory_free")
    FANS = Signal.metric("hardware.fan_status")
    PSUS = Signal.metric("hardware.psu_status")
    IN_OCTETS = Signal.metric("interface.in_octets")
    OUT_OCTETS = Signal.metric("interface.out_octets")
    IN_UNICAST = Signal.metric("interface.in_unicast_packets")
    OUT_UNICAST = Signal.metric("interface.out_unicast_packets")
    IN_MULTICAST = Signal.metric("interface.in_multicast_packets")
    OUT_MULTICAST = Signal.metric("interface.out_multicast_packets")
    IN_BROADCAST = Signal.metric("interface.in_broadcast_packets")
    OUT_BROADCAST = Signal.metric("interface.out_broadcast_packets")
    IN_ERRORS = Signal.metric("interface.in_errors")
    OUT_ERRORS = Signal.metric("interface.out_errors")
    IN_DISCARDS = Signal.metric("interface.in_discards")
    OUT_DISCARDS = Signal.metric("interface.out_discards")
    FCS_ERRORS = Signal.metric("interface.fcs_errors")
    ALIGNMENT_ERRORS = Signal.metric("interface.alignment_errors")
    SYMBOL_ERRORS = Signal.metric("interface.symbol_errors")
    FRAME_TOO_LONG = Signal.metric("interface.frame_too_long")
    LATE_COLLISIONS = Signal.metric("interface.late_collisions")
    SPEED = Signal.metric("interface.speed")
    OPER_STATUS = Signal.metric("interface.oper_status")
    ADMIN_STATUS = Signal.metric("interface.admin_status")

    # A node's health, summed up by the telemetry agent that collects it: the number of its interfaces or components
    # in a bad state now. The levels above a node read these, never the interfaces themselves.
    INTERFACES_DOWN = Signal("health", "interfaces_down", needs=frozenset({"interface.oper_status"}))
    INTERFACES_DISCARDING = Signal(
        "health", "interfaces_discarding", needs=frozenset({"interface.in_discards", "interface.out_discards"})
    )
    INTERFACES_ERRORING = Signal(
        "health", "interfaces_erroring", needs=frozenset({"interface.in_errors", "interface.out_errors"})
    )
    COMPONENTS_NOT_OK = Signal(
        "health", "components_not_ok", needs=frozenset({"hardware.fan_status", "hardware.psu_status"})
    )
    #: Interfaces whose traffic in or out is above 80 % of their speed.
    INTERFACES_HOT = Signal(
        "health", "interfaces_hot", needs=frozenset({"interface.in_octets", "interface.out_octets"})
    )
    #: Interfaces whose oper status changed since the agent's last summary.
    INTERFACES_FLAPPING = Signal("health", "interfaces_flapping", needs=frozenset({"interface.oper_status"}))

    # The inventory, written by ACEX every hour: each node it holds, and how long ago its configuration was last
    # collected. Beside what telemetry writes, it shows what is not measured.
    INVENTORY = Signal("inventory", "present")
    CONFIGURATION_AGE = Signal("inventory", "configuration_age", unit="s")

    # Exposure to CVEs, written by ACEX every hour: per node, the CVEs that affect it and are not resolved, by
    # severity, and those nobody has looked at yet.
    CVE_CRITICAL = Signal("cve", "critical")
    CVE_HIGH = Signal("cve", "high")
    CVE_UNTRIAGED = Signal("cve", "untriaged")

    # Compliance of each node, written by ACEX when it is measured and every hour: the same counts its compliance
    # pages sum, so that a percentage here is the percentage there.
    CONFIGURATION_DESIRED = Signal("compliance", "configuration_desired")
    CONFIGURATION_COMPLIANT = Signal("compliance", "configuration_compliant")
    SOFTWARE_GOLDEN = Signal("compliance", "software_golden")
    SOFTWARE_ACCEPTED = Signal("compliance", "software_accepted")
    SOFTWARE_NOT_ALLOWED = Signal("compliance", "software_not_allowed")
    SOFTWARE_NO_POLICY = Signal("compliance", "software_no_policy")
    SOFTWARE_UNKNOWN_VERSION = Signal("compliance", "software_unknown_version")

    # A change of a node's configuration, written by ACEX as it finds it, with its `source`: `apply` through the
    # intent flow, `shadow` for anything else (commands, changes on the device), `provision` by ZTP.
    CHANGE = Signal("config_change", "lines_changed", unit="lines")
    #: 1 for a change through the intent flow, 0 for any other: its mean is the share of changes under control.
    CHANGE_VIA_APPLY = Signal("config_change", "via_apply")


class Collected:
    """What the telemetry agents collect, as far as the dashboards go: the nodes of each metric, the labels the
    values are written with, and how large the sites are."""

    def __init__(self, components: list[TelemetryComponent]):
        self.nodes: dict[str, set[int]] = {}
        self.labels: set[str] = set()
        self.sites: dict[str, set[int]] = {}
        for component in components:
            metrics = component.metrics()
            for metric in metrics:
                self.nodes.setdefault(metric, set()).add(component.target_node())
            if metrics:
                tags = component.tags()
                self.labels |= set(tags)
                self.sites.setdefault(tags.get("site", ""), set()).add(component.target_node())

    @property
    def metrics(self) -> set[str]:
        return set(self.nodes)

    @property
    def any(self) -> bool:
        return bool(self.nodes)

    @property
    def largest_site(self) -> int:
        return max((len(nodes) for nodes in self.sites.values()), default=0)

    def has(self, *signals: Signal) -> bool:
        """Whether any of the signals is written; none named is what ACEX writes itself, which always is."""
        return not signals or any(signal.present(self) for signal in signals)


@dataclass(frozen=True)
class Variable:
    """A choice at the top of a dashboard: of one value, or of several with "All"."""

    name: str
    label: str
    multi: bool = True


class Selection:
    """The series a dashboard's variables select, as conditions of a query. A choice of one is matched as it is; a
    choice of several by a pattern, and "All" also matches a node without the tag, e.g. one in no region."""

    def __init__(self, variables: list[Variable]):
        self.variables = variables

    def conditions(self) -> list[str]:
        return [self.condition(v) for v in self.variables]

    @staticmethod
    def condition(variable: Variable) -> str:
        name = variable.name
        if not variable.multi:
            return f"\"{name}\" = '${{{name}}}'"
        # A tag is matched as it is stored; a coalesce of it would fail on the values InfluxDB has persisted.
        chosen = f"${{{name}:regex}}"
        return f"(\"{name}\" ~ '^({chosen})$' OR (\"{name}\" IS NULL AND '{chosen}' = '.*'))"


class Sql:
    """The SQL of the panels, over the series the dashboard's variables select.

    A value now is each series' latest within a short window; a place's state is counted over its nodes' latest
    values, in two steps, so that a node counts once however many values it wrote. A counter is read as the rate
    from each value to the one before it in its series, and a drop is a restart, not a negative rate.
    """

    #: How recent a value must be to be a node's state now: a few polling intervals.
    NOW = "5 minutes"
    #: Compliance is written every hour, so its latest value is within two.
    COMPLIANCE = "2 hours"
    #: A counter of bytes is shown in bits per second, as speeds are.
    BITS_PER_BYTE = 8
    #: A configuration collected within a day is fresh.
    FRESH = 86400
    TIME_RANGE = "$__timeFilter(time)"
    BUCKET = "$__dateBin(time) AS time"

    def __init__(self, selection: Selection):
        self.selection = selection

    def where(self, *conditions: str) -> str:
        return "WHERE " + " AND ".join([*conditions, *self.selection.conditions()])

    @staticmethod
    def within(window: str) -> str:
        return f"time > now() - INTERVAL '{window}'"

    @staticmethod
    def columns(labels) -> str:
        return ", ".join(f'"{label}"' for label in dict.fromkeys(labels))

    @classmethod
    def leading(cls, labels) -> str:
        """The labels as the first columns of a select, or nothing."""
        return f"{cls.columns(labels)}, " if labels else ""

    @classmethod
    def grouped(cls, labels, first: str = "") -> str:
        keys = [first] if first else []
        keys += [f'"{label}"' for label in dict.fromkeys(labels)]
        return f" GROUP BY {', '.join(keys)}" if keys else ""

    @staticmethod
    def present(signal: Signal) -> str:
        return f'"{signal.field}" IS NOT NULL'

    def latest(self, fields: dict[str, Signal], by: list[str], window: str) -> str:
        """The latest value of each field of one measurement, per series of `by`, under the names it is given."""
        first = next(iter(fields.values()))
        values = ", ".join(f'last_value("{s.field}" ORDER BY time) AS "{name}"' for name, s in fields.items())
        return (
            f'SELECT {self.leading(by)}{values} FROM "{first.measurement}" '
            f"{self.where(self.within(window), self.present(first))}{self.grouped(by)}"
        )

    def over_latest(self, inner: str, select: str, by: list[str], having: str = "") -> str:
        where = f' WHERE "v" {having}' if having else ""
        return f"WITH latest AS ({inner}) SELECT {self.leading(by)}{select} FROM latest{where}{self.grouped(by)}"

    def nodes(self, signal: Signal, by: list[str], name: str, condition: str | None = None, window: str = NOW) -> str:
        """The nodes, per `by`, with a value within the window, of those whose latest passes `condition`."""
        inner = self.latest({"v": signal}, ["node", *by], window)
        return self.over_latest(inner, f'count(*) AS "{name}"', by, condition or "")

    def total(self, signal: Signal, by: list[str], name: str, window: str = NOW) -> str:
        """The sum, per `by`, of each node's latest value: e.g. the interfaces down in a site."""
        inner = self.latest({"v": signal}, ["node", *by], window)
        return self.over_latest(inner, f'coalesce(sum("v"), 0) AS "{name}"', by)

    @staticmethod
    def ratio(part: list[Signal], whole: list[Signal]) -> str:
        parts = " + ".join(f'sum("{s.field}")' for s in part)
        wholes = " + ".join(f'sum("{s.field}")' for s in whole)
        return f"({parts}) * 100.0 / nullif({wholes}, 0)"

    def share(self, part: list[Signal], whole: list[Signal], by: list[str], name: str) -> str:
        """The percentage, per `by`, that the sum of the parts is of the sum of the whole over each node's latest:
        how compliance is summed."""
        inner = self.latest({s.field: s for s in [*part, *whole]}, ["node", *by], self.COMPLIANCE)
        return self.over_latest(inner, f'{self.ratio(part, whole)} AS "{name}"', by)

    def share_over_time(self, part: list[Signal], whole: list[Signal], by: list[str], name: str) -> str:
        """The same per bucket of at least the hour it is written in."""
        signals = {s.field: s for s in [*part, *whole]}
        first = part[0]
        values = ", ".join(f'last_value("{s.field}" ORDER BY time) AS "{s.field}"' for s in signals.values())
        inner = (
            f'SELECT {self.BUCKET}, {self.leading(["node", *by])}{values} FROM "{first.measurement}" '
            f"{self.where(self.TIME_RANGE, self.present(first))}{self.grouped(['node', *by], '1')}"
        )
        return (
            f'WITH b AS ({inner}) SELECT time, {self.leading(by)}{self.ratio(part, whole)} AS "{name}" FROM b'
            f"{self.grouped(by, 'time')} ORDER BY time"
        )

    def inventory(self, presence: Signal, by: list[str]) -> str:
        """Each node of the inventory with whether telemetry reaches it now and how old its configuration is."""
        inventory = self.latest(
            {"present": Signals.INVENTORY, "configuration_age": Signals.CONFIGURATION_AGE},
            ["node", *by],
            self.COMPLIANCE,
        )
        seen = (
            f'SELECT DISTINCT "node" AS "seen" FROM "{presence.measurement}" '
            f"{self.where(self.within(self.NOW), self.present(presence))}"
        )
        return f'WITH i AS ({inventory}), s AS ({seen}) SELECT * FROM i LEFT JOIN s ON i."node" = s."seen"'

    def coverage(self, presence: Signal, by: list[str], name: str) -> str:
        """The share of the nodes of the inventory that telemetry reaches now."""
        return (
            f'WITH n AS ({self.inventory(presence, by)}) SELECT {self.leading(by)}count("seen") * 100.0 / count(*) '
            f'AS "{name}" FROM n{self.grouped(by)}'
        )

    def fresh(self, by: list[str], name: str) -> str:
        """The share of the nodes of the inventory whose configuration was collected within a day."""
        inventory = self.latest(
            {"present": Signals.INVENTORY, "age": Signals.CONFIGURATION_AGE}, ["node", *by], self.COMPLIANCE
        )
        share = f'sum(CASE WHEN "age" < {self.FRESH} THEN 1 ELSE 0 END) * 100.0 / count(*)'
        return self.over_latest(inventory, f'{share} AS "{name}"', by)

    def blind_spots(self, presence: Signal) -> str:
        """The nodes of the inventory that no telemetry reaches now."""
        return (
            f'WITH n AS ({self.inventory(presence, ["site"])}) SELECT "node" AS "Node", "site" AS "Site", '
            f'"configuration_age" AS "Configuration collected" FROM n WHERE "seen" IS NULL ORDER BY "node"'
        )

    def flagged_over_time(self, signals: list[Signal], name: str) -> str:
        """Per bucket, the nodes with any of the flags raised: the nodes with a problem."""
        values = ", ".join(f'last_value("{s.field}" ORDER BY time) AS "{s.field}"' for s in signals)
        inner = (
            f'SELECT {self.BUCKET}, "node", {values} FROM "{signals[0].measurement}" '
            f'{self.where(self.TIME_RANGE, self.present(signals[0]))} GROUP BY 1, "node"'
        )
        raised = " OR ".join(f'"{s.field}" > 0' for s in signals)
        return (
            f'WITH b AS ({inner}) SELECT time, sum(CASE WHEN {raised} THEN 1 ELSE 0 END) AS "{name}" FROM b '
            "GROUP BY time ORDER BY time"
        )

    def nodes_over_time(self, signal: Signal, by: list[str], condition: str, name: str) -> str:
        """Per bucket, the nodes whose value passes `condition`: e.g. the nodes down."""
        inner = (
            f'SELECT {self.BUCKET}, {self.leading(["node", *by])}last_value("{signal.field}" ORDER BY time) AS "v" '
            f'FROM "{signal.measurement}" {self.where(self.TIME_RANGE, self.present(signal))}'
            f"{self.grouped(['node', *by], '1')}"
        )
        return (
            f'WITH b AS ({inner}) SELECT time, {self.leading(by)}sum(CASE WHEN "v" {condition} THEN 1 ELSE 0 END) '
            f'AS "{name}" FROM b{self.grouped(by, "time")} ORDER BY time'
        )

    @staticmethod
    def of_source(source: str | None) -> list[str]:
        return [f"\"source\" = '{source}'"] if source else []

    def events(self, signal: Signal, by: list[str], name: str, source: str | None = None) -> str:
        """The events in the range, per `by`, of one source or all."""
        return (
            f'SELECT {self.leading(by)}count(*) AS "{name}" FROM "{signal.measurement}" '
            f"{self.where(self.TIME_RANGE, *self.of_source(source))}{self.grouped(by)}"
        )

    def events_over_time(self, signal: Signal, name: str, source: str | None = None) -> str:
        return (
            f'SELECT {self.BUCKET}, count(*) AS "{name}" FROM "{signal.measurement}" '
            f"{self.where(self.TIME_RANGE, *self.of_source(source))} GROUP BY 1 ORDER BY 1"
        )

    def nodes_with_events(self, signal: Signal, name: str, source: str | None = None) -> str:
        return (
            f'SELECT count(DISTINCT "node") AS "{name}" FROM "{signal.measurement}" '
            f"{self.where(self.TIME_RANGE, *self.of_source(source))}"
        )

    def mean(self, signal: Signal, name: str, factor: float = 1) -> str:
        """The mean over the range, e.g. of `via_apply`, the share of changes under control."""
        return (
            f'SELECT avg("{signal.field}") * {factor:g} AS "{name}" FROM "{signal.measurement}" '
            f"{self.where(self.TIME_RANGE)}"
        )

    def rows(self, signal: Signal, columns: list[str], limit: int = 100) -> str:
        return (
            f'SELECT time, {self.columns(columns)} FROM "{signal.measurement}" {self.where(self.TIME_RANGE)} '
            f"ORDER BY time DESC LIMIT {limit}"
        )

    def series(self, signal: Signal, by: list[str], name: str | None = None) -> str:
        """A line per series of `by` over time: a gauge's mean per bucket, a state's worst, a counter's rate."""
        name = name or signal.field
        if signal.kind is MetricKind.counter:
            return self.rates(signal, by, name)
        fold = "max" if signal.kind is MetricKind.state else "avg"
        return (
            f'SELECT {self.BUCKET}, {self.leading(by)}{fold}("{signal.field}") AS "{name}" '
            f'FROM "{signal.measurement}" {self.where(self.TIME_RANGE, self.present(signal))}'
            f"{self.grouped(by, '1')} ORDER BY 1"
        )

    def deltas(self, signal: Signal, by: list[str], time: str, extra: str = "") -> str:
        """Each value of a counter with what it grew by since the one before it in its series, and in how long."""
        series = self.columns(["node", *by, *signal.labels])
        window = f"PARTITION BY {series} ORDER BY time"
        field_ = f'"{signal.field}"'
        return (
            f"SELECT time, {series}{extra}, {field_} - lag({field_}) OVER ({window}) AS delta, "
            f"date_part('epoch', time) - date_part('epoch', lag(time) OVER ({window})) AS secs "
            f'FROM "{signal.measurement}" {self.where(time, self.present(signal))}'
        )

    def per_second(self, signal: Signal) -> str:
        factor = f" * {self.BITS_PER_BYTE}" if signal.unit == "bytes" else ""
        return f"delta / secs{factor}"

    def utilization_of(self, octets: Signal) -> str:
        """Traffic as a share of the speed in Mbit/s, which the same walk of the interface table writes."""
        return f'delta / secs * {self.BITS_PER_BYTE} / ("speed" * 10000.0)'

    def rates(self, signal: Signal, by: list[str], name: str, value: str | None = None) -> str:
        """A counter's rate per bucket and series of `by`: each series' mean rate in the bucket, summed over the
        series of a line."""
        series = ["node", *by, *signal.labels]
        extra = ', "speed"' if value else ""
        return (
            f"WITH d AS ({self.deltas(signal, by, self.TIME_RANGE, extra)}), "
            f"s AS (SELECT {self.BUCKET}, {self.columns(series)}, avg({value or self.per_second(signal)}) AS r "
            f"FROM d WHERE delta >= 0 AND secs > 0 GROUP BY 1, {self.columns(series)}) "
            f'SELECT time, {self.leading(by)}sum(r) AS "{name}" FROM s{self.grouped(by, "time")} ORDER BY time'
        )

    def utilization(self, octets: Signal, by: list[str], name: str) -> str:
        return self.rates(octets, by, name, self.utilization_of(octets))

    def now(self, signal: Signal, by: list[str], name: str, window: str = "10 minutes") -> str:
        """Each value of `by` now: a counter's latest rate summed over its series, a state's worst, anything else the
        mean of its series' latest values."""
        if signal.kind is MetricKind.counter:
            return self.rate_now(signal, by, name, self.per_second(signal), window)
        inner = self.latest({"v": signal}, ["node", *by, *signal.labels], window)
        fold = "max" if signal.kind is MetricKind.state else "avg"
        return self.over_latest(inner, f'{fold}("v") AS "{name}"', by)

    def rate_now(self, signal: Signal, by: list[str], name: str, value: str, window: str = "10 minutes") -> str:
        series = ["node", *by, *signal.labels]
        extra = ', "speed"' if "speed" in value else ""
        return (
            f"WITH d AS ({self.deltas(signal, by, self.within(window), extra)}), "
            f"s AS (SELECT {self.columns(series)}, last_value({value} ORDER BY time) AS r FROM d "
            f"WHERE delta >= 0 AND secs > 0 GROUP BY {self.columns(series)}) "
            f'SELECT {self.leading(by)}sum(r) AS "{name}" FROM s{self.grouped(by)}'
        )

    def utilization_now(self, octets: Signal, by: list[str], name: str) -> str:
        return self.rate_now(octets, by, name, self.utilization_of(octets))

    def samples(self, signal: Signal, by: list[str]) -> str:
        return (
            f'SELECT {self.BUCKET}, {self.leading(by)}count("{signal.field}") AS "samples" '
            f'FROM "{signal.measurement}" {self.where(self.TIME_RANGE, self.present(signal))}'
            f"{self.grouped(by, '1')} ORDER BY 1"
        )

    def last_seen(self, signal: Signal, by: list[str]) -> str:
        """Each series' last value in a day: the oldest first are the silent ones."""
        return (
            f'SELECT {self.leading(by)}max(time) AS "Last value" FROM "{signal.measurement}" '
            f'{self.where(self.within("1 day"), self.present(signal))}{self.grouped(by)} ORDER BY "Last value"'
        )

    def versions(self) -> str:
        """The nodes on each version of each hardware model now."""
        inner = (
            'SELECT "node", last_value("hardware_model" ORDER BY time) AS "Model", '
            'last_value("os_version" ORDER BY time) AS "Version" FROM "compliance" '
            f'{self.where(self.within(self.COMPLIANCE))} GROUP BY "node"'
        )
        return (
            f'WITH latest AS ({inner}) SELECT "Model", "Version", count(*) AS "Nodes" FROM latest '
            'GROUP BY "Model", "Version" ORDER BY "Nodes" DESC'
        )

    def versions_over_time(self) -> str:
        """The nodes on each version per bucket: how an upgrade rolls out."""
        inner = (
            f'SELECT {self.BUCKET}, "node", last_value("os_version" ORDER BY time) AS "version" FROM "compliance" '
            f'{self.where(self.TIME_RANGE)} GROUP BY 1, "node"'
        )
        return (
            f'WITH b AS ({inner}) SELECT time, "version", count(*) AS "nodes" FROM b '
            'GROUP BY time, "version" ORDER BY time'
        )

    def values(self, variable: Variable, table: str, before: list[Variable]) -> str:
        """The values a variable can take: those written in the last day, narrowed by the variables before it."""
        conditions = [self.within("1 day"), f'"{variable.name}" IS NOT NULL', f"\"{variable.name}\" != ''"]
        conditions += Selection(before).conditions()
        return f'SELECT DISTINCT "{variable.name}" FROM "{table}" WHERE {" AND ".join(conditions)} ORDER BY 1'
