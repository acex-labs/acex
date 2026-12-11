from typing import ClassVar

from acex.observability.capability import TelemetryCapability
from acex.observability.components.base import NodeTarget, TelegrafProcessor, TelemetryComponent
from acex_devkit.metrics import MetricCatalog, MetricSource, SnmpBinding
from acex_devkit.models.metrics import MetricKind

CATALOG = MetricCatalog()


class SnmpTelemetry(TelemetryComponent):
    """The metrics of one domain that a node's SNMP bindings read, polled by one `[[inputs.snmp]]`.

    Scalars are fields of the input, named after their metric; the columns of a table are walked together, with the
    columns that give labels as tags, and the rows a binding keeps (`where`) kept as they are read. A scale by a power
    of ten below one is applied as telegraf reads, any other by a scale processor; a vendor's states are mapped to the
    catalog's by an enum processor, and a label read from a row's index is named by a rename processor, each for the
    nodes whose binding has them.
    """

    kind: ClassVar[str] = "snmp"
    capability: ClassVar[TelemetryCapability | None] = TelemetryCapability.snmp
    source: ClassVar[MetricSource | None] = MetricSource.snmp
    #: The tags a table's rows are kept by, dropped as they are read.
    WHERE: ClassVar[str] = "acex_where_"

    def __init__(self, target: NodeTarget, domain: str, bindings: dict[str, SnmpBinding], community: str = "public"):
        self.target = target
        #: The measurement, which is the domain of the metrics.
        self.measurement = domain
        #: Per metric of the domain, by its name in the domain, the rule it is read by.
        self.bindings = {
            metric.removeprefix(f"{domain}."): binding
            for metric, binding in sorted(bindings.items())
            if metric.startswith(f"{domain}.")
        }
        self.community = community

    @property
    def node_id(self) -> int:
        return self.target.node_id

    def target_id(self) -> str:
        return f"node:{self.target.node_id}:{self.measurement}"

    def target_node(self) -> int | None:
        return self.target.node_id

    def tags(self) -> dict[str, str]:
        return {**self.target.tags(), "source": self.source.value}

    def metrics(self) -> set[str]:
        return {f"{self.measurement}.{name}" for name in self.bindings}

    def telegraf_input(self) -> dict | None:
        config = {
            "agents": [f"udp://{self.target.target_ip}:161"],
            # The measurement is shared by every node, as for ping; the node is a tag. A measurement named after
            # the node would make a table for each node, which no dashboard can query as one.
            "name": self.measurement,
            "version": 2,
            "community": self.community,
        }
        kept = self._kept_rows()
        if kept:
            # A table's rows are kept by what they are tagged with as they are read, and the tags are dropped then.
            config["metricpass"] = " && ".join(kept)
            config["tagexclude"] = [f"{self.WHERE}*"]
        return {
            "plugin": "snmp",
            "config": config,
            "tags": self.tags(),
            "subtables": self._fields() + self._subtables(),
        }

    def telegraf_processors(self) -> list[TelegrafProcessor]:
        """Per node: the device's states mapped to the catalog's, values scaled by other than a power of ten, and a
        label read from a row's index named. Telegraf passes a metric that matches any one key of a `tagpass`, so the
        blocks are narrowed by the node alone; the metric's source follows from the node."""
        node = frozenset({self.target.node_id})
        blocks: list[TelegrafProcessor] = []
        mappings = [
            {"field": name, "value_mappings": self._state_values(name, binding)}
            for name, binding in self.bindings.items()
            if binding.states
        ]
        if mappings:
            blocks.append(TelegrafProcessor("enum", {"namepass": [self.measurement], "mapping": mappings}, node))
        factors: dict[float, list[str]] = {}
        for name, binding in self.bindings.items():
            if binding.scale is not None and binding.decimals is None:
                factors.setdefault(float(binding.scale), []).append(name)
        if factors:
            scaling = [{"fields": names, "factor": factor} for factor, names in sorted(factors.items())]
            blocks.append(TelegrafProcessor("scale", {"namepass": [self.measurement], "scaling": scaling}, node))
        for columns in self._tables():
            label = next((k for k, v in columns[0][1].labels.items() if v == SnmpBinding.INDEX), None)
            if label is not None:
                config = {
                    "namepass": [self.measurement],
                    "metricpass": self._any_of(columns),
                    "replace": [{"tag": "index", "dest": label}],
                }
                blocks.append(TelegrafProcessor("rename", config, node))
        return blocks

    def _fields(self) -> list[dict]:
        return [
            {"name": "field", "data": self._field(name, binding)}
            for name, binding in self.bindings.items()
            if binding.table is None
        ]

    def _tables(self) -> list[list[tuple[str, SnmpBinding]]]:
        """The columns walked together: of one table, read with the same labels and rows, so that each metric is
        written with its own labels only and a table read otherwise by another metric is walked apart."""
        tables: dict[tuple, list[tuple[str, SnmpBinding]]] = {}
        for name, binding in self.bindings.items():
            if binding.table is not None:
                where = tuple(sorted((oid, tuple(str(v) for v in values)) for oid, values in binding.where.items()))
                tables.setdefault((binding.table, tuple(sorted(binding.labels.items())), where), []).append(
                    (name, binding)
                )
        return list(tables.values())

    def _subtables(self) -> list[dict]:
        subtables: list[dict] = []
        for i, columns in enumerate(self._tables()):
            first = columns[0][1]
            table = {"name": self.measurement}
            if SnmpBinding.INDEX in first.labels.values():
                table["index_as_tag"] = True
            subtables.append({"name": "table", "data": table})
            tags = {label: oid for label, oid in first.labels.items() if oid != SnmpBinding.INDEX}
            tags |= {self._where_tag(i, j): oid for j, oid in enumerate(first.where)}
            subtables += [
                {"name": "table.field", "data": {"oid": oid, "name": tag, "is_tag": True}}
                for tag, oid in sorted(tags.items())
            ]
            subtables += [{"name": "table.field", "data": self._field(name, binding)} for name, binding in columns]
        return subtables

    def _kept_rows(self) -> list[str]:
        """Per table read with `where`, a CEL condition: its rows have a value of each column it names."""
        kept = []
        for i, columns in enumerate(self._tables()):
            for j, values in enumerate(columns[0][1].where.values()):
                tag, allowed = self._where_tag(i, j), ", ".join(f"'{v}'" for v in values)
                kept.append(f"(!({self._any_of(columns)}) || ('{tag}' in tags && tags['{tag}'] in [{allowed}]))")
        return kept

    def _where_tag(self, table: int, column: int) -> str:
        return f"{self.WHERE}{table}_{column}"

    @staticmethod
    def _any_of(columns: list[tuple[str, SnmpBinding]]) -> str:
        """A CEL condition: the metric is a row of these columns."""
        return " || ".join(f"'{name}' in fields" for name, _ in columns)

    def _field(self, name: str, binding: SnmpBinding) -> dict:
        field = {"oid": binding.oid, "name": name}
        if binding.decimals:
            field["conversion"] = f"float({binding.decimals})"
        elif CATALOG.get(f"{self.measurement}.{name}").kind is MetricKind.gauge:
            # A gauge is a float whoever reads it: an integer from one vendor and a scaled value from another would
            # be two types of one column, which InfluxDB refuses.
            field["conversion"] = "float"
        return field

    def _state_values(self, name: str, binding: SnmpBinding) -> dict[str, int]:
        """The device's values of the metric's states, each to the catalog's value of the same state."""
        catalog = {label: value for value, label in CATALOG.get(f"{self.measurement}.{name}").states.items()}
        return {str(value): catalog[state] for value, state in binding.states.items()}
