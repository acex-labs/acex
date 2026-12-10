from typing import ClassVar

from acex.observability.capability import TelemetryCapability
from acex.observability.components.base import NodeTarget, TelegrafProcessor, TelemetryComponent
from acex_devkit.metrics import MetricCatalog, MetricSource, SnmpBinding

CATALOG = MetricCatalog()


class SnmpTelemetry(TelemetryComponent):
    """The metrics of one domain that a node's SNMP bindings read, polled by one `[[inputs.snmp]]`.

    Scalars are fields of the input, named after their metric; the columns of a table are walked together, with the
    columns that give labels as tags. Values are scaled as telegraf reads them, and a vendor's states are mapped to the
    catalog's by an enum processor for the nodes whose binding has them.
    """

    kind: ClassVar[str] = "snmp"
    capability: ClassVar[TelemetryCapability | None] = TelemetryCapability.snmp
    source: ClassVar[MetricSource | None] = MetricSource.snmp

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
        return {
            "plugin": "snmp",
            "config": {
                "agents": [f"udp://{self.target.target_ip}:161"],
                # The measurement is shared by every node, as for ping; the node is a tag. A measurement named after
                # the node would make a table for each node, which no dashboard can query as one.
                "name": self.measurement,
                "version": 2,
                "community": self.community,
            },
            "tags": self.tags(),
            "subtables": self._fields() + self._tables(),
        }

    def telegraf_processors(self) -> list[TelegrafProcessor]:
        mappings = [
            {"field": name, "value_mappings": self._state_values(name, binding)}
            for name, binding in self.bindings.items()
            if binding.states
        ]
        if not mappings:
            return []
        return [
            TelegrafProcessor(
                "enum",
                {"namepass": [self.measurement], "tagpass": {"source": [self.source.value]}, "mapping": mappings},
                node_ids=frozenset({self.target.node_id}),
            )
        ]

    def _fields(self) -> list[dict]:
        return [
            {"name": "field", "data": self._field(name, binding)}
            for name, binding in self.bindings.items()
            if binding.table is None
        ]

    def _tables(self) -> list[dict]:
        tables: dict[str, list[tuple[str, SnmpBinding]]] = {}
        for name, binding in self.bindings.items():
            if binding.table is not None:
                tables.setdefault(binding.table, []).append((name, binding))
        subtables: list[dict] = []
        for columns in tables.values():
            subtables.append({"name": "table", "data": {"name": self.measurement}})
            labels = {label: oid for _, binding in columns for label, oid in binding.labels.items()}
            subtables += [
                {"name": "table.field", "data": {"oid": oid, "name": label, "is_tag": True}}
                for label, oid in sorted(labels.items())
            ]
            subtables += [{"name": "table.field", "data": self._field(name, binding)} for name, binding in columns]
        return subtables

    @staticmethod
    def _field(name: str, binding: SnmpBinding) -> dict:
        field = {"oid": binding.oid, "name": name}
        if binding.decimals:
            field["conversion"] = f"float({binding.decimals})"
        return field

    def _state_values(self, name: str, binding: SnmpBinding) -> dict[str, int]:
        """The device's values of the metric's states, each to the catalog's value of the same state."""
        catalog = {label: value for value, label in CATALOG.get(f"{self.measurement}.{name}").states.items()}
        return {str(value): catalog[state] for value, state in binding.states.items()}
