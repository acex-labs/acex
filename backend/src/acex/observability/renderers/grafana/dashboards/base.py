"""What every generated dashboard shares: its layout, its variables, the links between the levels, and the changes of
configuration drawn over its time series."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from acex.observability.renderers.grafana.builder import (
    barchart_panel,
    bargauge_panel,
    dashboard_link,
    grid_pos,
    make_dashboard,
    query_variable,
    row_panel,
    sql_annotation,
    sql_target,
    stat_panel,
    state_timeline_panel,
    table_panel,
    timeseries_panel,
)
from acex.observability.renderers.grafana.dashboards.signals import (
    Collected,
    Selection,
    Signal,
    Signals,
    Sql,
    Variable,
)
from acex_devkit.models.metrics import MetricKind


class Look:
    """Units, thresholds and colours."""

    #: The Grafana unit of each of the catalog's units; a counter's is that of its rate.
    UNITS = {"ms": "ms", "percent": "percent", "s": "s", "bytes": "bytes", "Mbit/s": "Mbits", "lines": "short"}
    RATE_UNITS = {"bytes": "bps", "packets": "pps", "errors": "pps"}

    #: Anything above zero is a problem.
    PROBLEMS = [{"color": "green", "value": None}, {"color": "red", "value": 1}]
    #: Anything above zero is worth a look.
    NOTABLE = [{"color": "text", "value": None}, {"color": "orange", "value": 1}]
    COMPLIANCE = [
        {"color": "red", "value": None},
        {"color": "orange", "value": 80},
        {"color": "yellow", "value": 95},
        {"color": "green", "value": 99.5},
    ]
    LATENCY = [
        {"color": "green", "value": None},
        {"color": "yellow", "value": 50},
        {"color": "orange", "value": 150},
        {"color": "red", "value": 500},
    ]
    LOSS = [
        {"color": "green", "value": None},
        {"color": "yellow", "value": 1},
        {"color": "orange", "value": 25},
        {"color": "red", "value": 75},
    ]
    UPTIME = [
        {"color": "red", "value": None},
        {"color": "orange", "value": 3600},
        {"color": "yellow", "value": 86400},
        {"color": "green", "value": 604800},
    ]
    LOAD = [{"color": "green", "value": None}, {"color": "yellow", "value": 70}, {"color": "red", "value": 90}]
    SAMPLES = [{"color": "red", "value": None}, {"color": "green", "value": 1}]
    #: The share of changes made through the intent flow.
    CONTROLLED = [
        {"color": "red", "value": None},
        {"color": "orange", "value": 50},
        {"color": "yellow", "value": 80},
        {"color": "green", "value": 95},
    ]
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
    SOURCE_COLORS = {"apply": "green", "shadow": "orange", "provision": "blue"}

    @classmethod
    def unit(cls, signal: Signal) -> str:
        return (cls.RATE_UNITS if signal.kind is MetricKind.counter else cls.UNITS).get(signal.unit, "short")

    @classmethod
    def state_mappings(cls, signal: Signal) -> list[dict]:
        options = {
            str(value): {"text": state, "color": cls.STATE_COLORS.get(state, "text"), "index": i}
            for i, (value, state) in enumerate(sorted(signal.states.items()))
        }
        return [{"type": "value", "options": options}]

    @staticmethod
    def named(labels: list[str], fallback: str = "") -> str:
        """How a line is named: by the labels that tell it from the others."""
        return " ".join(f"${{__field.labels.{label}}}" for label in labels) or fallback

    @staticmethod
    def colored(names: dict[str, str]) -> list[dict]:
        return [
            {
                "matcher": {"id": "byName", "options": name},
                "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
            }
            for name, color in names.items()
        ]


class Board:
    """Panels laid out in rows across the 24 columns, numbered as they are added. A panel given as None is left out
    and the others of its row share the width."""

    WIDTH = 24

    def __init__(self):
        self.panels: list[dict] = []
        self.y = 0

    def section(self, title: str) -> None:
        self.panels.append(row_panel(len(self.panels) + 1, title, self.y))
        self.y += 1

    def row(self, height: int, *panels: dict | None) -> None:
        shown = [p for p in panels if p]
        if not shown:
            return
        width = self.WIDTH // len(shown)
        for i, panel in enumerate(shown):
            panel["id"] = len(self.panels) + 1
            panel["gridPos"] = grid_pos(i * width, self.y, width, height)
            self.panels.append(panel)
        self.y += height

    def drop_empty_sections(self) -> None:
        """A section with no panel under it is left out."""
        kept = [p for i, p in enumerate(self.panels) if p["type"] != "row" or self._has_panels(i)]
        for i, panel in enumerate(kept, 1):
            panel["id"] = i
        self.panels = kept

    def _has_panels(self, index: int) -> bool:
        following = self.panels[index + 1 : index + 2]
        return bool(following) and following[0]["type"] != "row"


class Panels:
    """The panels of one dashboard, each of a signal or several, read through the dashboard's selection."""

    #: The smallest bucket: a polling interval, so that a bucket between two samples is not empty.
    MIN_INTERVAL = "1m"

    def __init__(self, q: Sql, collected: Collected):
        self.q = q
        self.collected = collected

    def stat(self, title: str, query: str, unit: str = "short", thresholds=None, description=None, signals=()):
        if not self.collected.has(*signals):
            return None
        panel = stat_panel(
            0,
            title,
            [sql_target(query, result_format="table")],
            {},
            unit=unit,
            thresholds=thresholds,
            description=description,
        )
        if unit == "short":
            panel["fieldConfig"]["defaults"]["noValue"] = "0"  # nothing counted is none
        return panel

    def trend(
        self,
        title: str,
        query: str,
        period: str,
        unit: str = "short",
        thresholds=None,
        better: str = "up",
        description=None,
        signals=(),
    ):
        """A value now with its line over the period and how much it changed since the period's start, green when it
        went the better way."""
        if not self.collected.has(*signals):
            return None
        panel = stat_panel(0, title, [sql_target(query)], {}, unit=unit, thresholds=thresholds, description=description)
        panel["options"].update(
            {
                "graphMode": "area",
                "showPercentChange": True,
                "percentChangeColorMode": "standard" if better == "up" else "inverted",
            }
        )
        panel["timeFrom"] = period
        # A bucket of a day over a week, of an hour over a day: compliance is written every hour.
        panel["interval"] = "1d" if period.endswith("d") and period != "1d" else "1h"
        return panel

    def series(self, title: str, signal: Signal, by: list[str], description=None, thresholds=None):
        """A line per series of `by`; a state as a timeline of its states."""
        if not signal.present(self.collected):
            return None
        target = sql_target(self.q.series(signal, by))
        if signal.kind is MetricKind.state:
            panel = state_timeline_panel(0, title, [target], {}, description=description)
            panel["fieldConfig"]["defaults"]["mappings"] = Look.state_mappings(signal)
        else:
            panel = timeseries_panel(0, title, [target], {}, unit=Look.unit(signal), description=description)
            if thresholds:
                panel["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": thresholds}
        panel["fieldConfig"]["defaults"]["displayName"] = Look.named(by, title)
        panel["interval"] = self.MIN_INTERVAL
        return panel

    def lines(self, title: str, queries: list[str], unit: str, signals: list[Signal], by=(), description=None):
        """One time series panel of several queries, each line named by its column and the labels `by`."""
        if not self.collected.has(*signals):
            return None
        targets = [sql_target(q, ref_id=chr(65 + i)) for i, q in enumerate(queries)]
        panel = timeseries_panel(0, title, targets, {}, unit=unit, description=description)
        if by:
            panel["fieldConfig"]["defaults"]["displayName"] = Look.named(list(by))
        panel["interval"] = self.MIN_INTERVAL
        return panel

    def timeline(self, title: str, query: str, by: list[str], thresholds, signals: list[Signal], description=None):
        if not self.collected.has(*signals):
            return None
        panel = state_timeline_panel(0, title, [sql_target(query)], {}, thresholds=thresholds, description=description)
        panel["fieldConfig"]["defaults"]["displayName"] = Look.named(by, title)
        panel["interval"] = self.MIN_INTERVAL
        return panel

    def top(
        self,
        title: str,
        query: str,
        by: list[str],
        unit: str,
        signals: list[Signal],
        thresholds=None,
        description=None,
        limit: int = 10,
    ):
        """The series with the highest mean over the range."""
        if not self.collected.has(*signals):
            return None
        panel = bargauge_panel(
            0, title, [sql_target(query)], {}, unit=unit, thresholds=thresholds, limit=limit, description=description
        )
        panel["fieldConfig"]["defaults"]["displayName"] = Look.named(by, title)
        panel["interval"] = self.MIN_INTERVAL
        return panel

    def table(
        self,
        title: str,
        key: str,
        columns: list["Column"],
        link: str | None = None,
        description=None,
        sort_by: str | None = None,
        extra_key_columns: tuple[str, ...] = (),
    ):
        """A row per value of `key`, a column per query, joined on the key. Columns of signals not collected are
        left out, and the table with them when none is left."""
        shown = [c for c in columns if self.collected.has(*c.signals)]
        if not shown:
            return None
        targets = [sql_target(c.query, ref_id=f"Q{i}", result_format="table") for i, c in enumerate(shown)]
        key_override = {
            "matcher": {"id": "byName", "options": key},
            "properties": [
                {"id": "custom.width", "value": 180},
                {
                    "id": "mappings",
                    "value": [{"type": "special", "options": {"match": "null+nan", "result": {"text": "(none)"}}}],
                },
            ],
        }
        if link:
            key_override["properties"].append({"id": "links", "value": [{"title": "Open", "url": link}]})
        order = [key, *extra_key_columns, *(c.name for c in shown)]
        transformations = [
            {"id": "joinByField", "options": {"byField": key, "mode": "outer"}},
            {"id": "organize", "options": {"indexByName": {name: i for i, name in enumerate(order)}}},
        ]
        return table_panel(
            0,
            title,
            targets,
            {},
            transformations=transformations,
            overrides=[key_override, *(c.override() for c in shown)],
            description=description,
            sort_by=sort_by,
        )

    def changes_by_source(self, title: str, key: str, description=None):
        """Per value of `key`, the changes through the intent flow beside the others, as stacked bars."""
        targets = [
            sql_target(self.q.events(Signals.CHANGE, [key], name, source=name), ref_id=f"Q{i}", result_format="table")
            for i, name in enumerate(Look.SOURCE_COLORS)
        ]
        transformations = [{"id": "joinByField", "options": {"byField": key, "mode": "outer"}}]
        return barchart_panel(
            0,
            title,
            targets,
            {},
            transformations=transformations,
            overrides=Look.colored(Look.SOURCE_COLORS),
            description=description,
        )

    def changes_over_time(self, title: str, description=None):
        targets = [
            sql_target(self.q.events_over_time(Signals.CHANGE, name, source=name), ref_id=f"Q{i}")
            for i, name in enumerate(Look.SOURCE_COLORS)
        ]
        panel = timeseries_panel(0, title, targets, {}, unit="short", description=description, stacked_bars=True)
        panel["fieldConfig"]["overrides"] = Look.colored(Look.SOURCE_COLORS)
        panel["interval"] = "1h"
        return panel

    def compliance_over_time(self, title: str, kind: str, by: list[str], description=None):
        part, whole = Compliance.FORMULAS[kind]
        query = self.q.share_over_time(part, whole, by, kind)
        panel = timeseries_panel(
            0, title, [sql_target(query)], {}, unit="percent", description=description, span_nulls=True
        )
        panel["fieldConfig"]["defaults"].update({"min": 0, "max": 100, "displayName": Look.named(by, title)})
        panel["interval"] = "1h"
        return panel


@dataclass(frozen=True)
class Column:
    """A column of a table: its name, the query that gives it per key, and how it is shown."""

    name: str
    query: str
    signals: tuple[Signal, ...] = ()
    unit: str | None = None
    thresholds: list | None = None
    mappings: list | None = None
    decimals: int | None = None
    hidden: bool = False

    def override(self) -> dict:
        properties: list[dict] = []
        if self.unit:
            properties.append({"id": "unit", "value": self.unit})
        if self.decimals is not None:
            properties.append({"id": "decimals", "value": self.decimals})
        if self.thresholds:
            properties += [
                {"id": "thresholds", "value": {"mode": "absolute", "steps": self.thresholds}},
                {"id": "custom.cellOptions", "value": {"type": "color-text"}},
            ]
        if self.mappings:
            properties.append({"id": "mappings", "value": self.mappings})
        if self.hidden:
            properties.append({"id": "custom.hidden", "value": True})
        return {"matcher": {"id": "byName", "options": self.name}, "properties": properties}


class Compliance:
    """How compliance is summed: the parts of each kind over its whole, as ACEX sums it."""

    CONFIGURATION = ([Signals.CONFIGURATION_COMPLIANT], [Signals.CONFIGURATION_DESIRED])
    SOFTWARE = (
        [Signals.SOFTWARE_GOLDEN, Signals.SOFTWARE_ACCEPTED],
        [Signals.SOFTWARE_GOLDEN, Signals.SOFTWARE_ACCEPTED, Signals.SOFTWARE_NOT_ALLOWED],
    )
    FORMULAS = {"configuration": CONFIGURATION, "software": SOFTWARE}


class GeneratedDashboard(ABC):
    """A dashboard ACEX generates from what is collected and where the nodes stand."""

    uid: str
    title: str
    description: str
    time_from = "now-6h"
    #: Whether changes of configuration are drawn over its time series from the start.
    annotate = True

    def offered(self, collected: Collected) -> bool:
        return collected.any

    def render(self, collected: Collected) -> dict | None:
        if not self.offered(collected):
            return None
        variables = self.variables(collected)
        panels = Panels(Sql(Selection(variables)), collected)
        board = Board()
        self.build(board, panels, collected)
        board.drop_empty_sections()
        return make_dashboard(
            uid=self.uid,
            title=self.title,
            description=self.description,
            panels=board.panels,
            tags=["acex"],
            templating=self.templating(variables, collected),
            annotations=[self.changes(panels.q)],
            links=[dashboard_link(title, uid) for uid, title in NAVIGATION if uid != self.uid],
            time_from=self.time_from,
        )

    @abstractmethod
    def build(self, board: Board, panels: Panels, collected: Collected) -> None: ...

    def variables(self, collected: Collected) -> list[Variable]:
        return []

    @staticmethod
    def places(collected: Collected) -> list[Variable]:
        """The levels of place the nodes are modelled with: a region and a zone only where some node has one."""
        found = [Variable("region", "Region"), Variable("availability_zone", "Availability zone")]
        return [v for v in found if v.name in collected.labels]

    @staticmethod
    def source_of(variable: Variable, collected: Collected) -> str:
        """The table a variable's values are read from: interfaces from theirs, places from what every node has."""
        if variable.name == "interface":
            return Signals.OPER_STATUS.measurement if Signals.OPER_STATUS.present(collected) else "interface"
        found = [Signals.LOSS, Signals.UPTIME, Signals.INTERFACES_DOWN]
        return next((s.measurement for s in found if s.present(collected)), Signals.CONFIGURATION_DESIRED.measurement)

    def templating(self, variables: list[Variable], collected: Collected) -> list[dict]:
        found = []
        for i, variable in enumerate(variables):
            query = Sql(Selection([])).values(variable, self.source_of(variable, collected), variables[:i])
            built = query_variable(
                name=variable.name,
                label=variable.label,
                query=query,
                refresh=2,
                multi=variable.multi,
                include_all=variable.multi,
            )
            if variable.multi:
                # "All" matches a value that is missing as well: a node in no region has no tag `region`.
                built["allValue"] = ".*"
            found.append(built)
        return found

    def changes(self, q: Sql) -> dict:
        query = (
            'SELECT time, "summary" AS text, concat("source", \',\', "node") AS tags FROM "config_change" '
            f"{q.where(q.TIME_RANGE)}"
        )
        return sql_annotation("Configuration changes", query, color="orange", enable=self.annotate)


#: The dashboards in the order of the links at the top of each.
NAVIGATION = [
    ("acex-global", "Network overview"),
    ("acex-region", "Region overview"),
    ("acex-site", "Site overview"),
    ("acex-node", "Node details"),
    ("acex-interface", "Interface details"),
    ("acex-changes-compliance", "Changes and compliance"),
    ("acex-collection", "Telemetry collection"),
]
