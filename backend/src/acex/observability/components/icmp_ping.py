from typing import ClassVar

from acex.observability.capability import TelemetryCapability
from acex.observability.components.base import NodeTarget, TelegrafProcessor, TelemetryComponent
from acex_devkit.metrics import IcmpBinding, MetricSource


class IcmpPingTelemetry(TelemetryComponent):
    """
    ICMP ping observation for a single node-instance.

    Maps to telegraf's `[[inputs.ping]]` plugin and writes the `reachability` metrics of the catalog: the ping fields
    the bindings name, renamed to the metrics' own names by one processor shared by every node.
    """

    kind: ClassVar[str] = "icmp_ping"
    measurement: ClassVar[str] = "reachability"
    capability: ClassVar[TelemetryCapability | None] = TelemetryCapability.icmp
    source: ClassVar[MetricSource | None] = MetricSource.icmp

    def __init__(self, target: NodeTarget, bindings: dict[str, IcmpBinding]):
        self.target = target
        #: Per metric of the domain, the ping field it is read from.
        self.fields = {
            metric.removeprefix(f"{self.measurement}."): binding.field
            for metric, binding in bindings.items()
            if metric.startswith(f"{self.measurement}.")
        }

    @property
    def node_id(self) -> int:
        return self.target.node_id

    def target_id(self) -> str:
        return f"node:{self.target.node_id}"

    def target_node(self) -> int | None:
        return self.target.node_id

    def tags(self) -> dict[str, str]:
        return {**self.target.tags(), "source": self.source.value}

    def metrics(self) -> set[str]:
        return {f"{self.measurement}.{name}" for name in self.fields}

    def telegraf_input(self) -> dict | None:
        return {
            "plugin": "ping",
            "config": {
                "urls": [self.target.target_ip],
                "method": "native",
                "count": 3,
                "ping_interval": 1.0,
                "timeout": 5.0,
                "name_override": self.measurement,
                "fieldinclude": sorted(self.fields.values()),
            },
            "tags": self.tags(),
        }

    def telegraf_processors(self) -> list[TelegrafProcessor]:
        renames = [{"field": field, "dest": name} for name, field in sorted(self.fields.items()) if field != name]
        if not renames:
            return []
        return [
            TelegrafProcessor(
                "rename",
                {
                    "namepass": [self.measurement],
                    "tagpass": {"source": [self.source.value]},
                    "replace": renames,
                },
            )
        ]
