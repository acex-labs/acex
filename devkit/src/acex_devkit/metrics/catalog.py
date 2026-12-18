"""The metrics ACEX knows, by name, and what a query about each may ask.

A definition says what a metric is, never where it comes from: which OID or path gives it on which platform is the
binding catalog's concern. Names are of the domain (`interface.in_octets`), not of a way to collect.
"""

from collections.abc import Iterable, Iterator

from acex_devkit.models.metrics import (
    Aggregate,
    MetricDefinition,
    MetricKind,
    MetricQuery,
    Transform,
    Utilization,
)

#: Every metric has these: where the node is, and the telemetry agent that collected the value. Two agents measuring
#: one node give two series, which is what a probe from several places is for.
COMMON_LABELS = ["node_id", "node", "site", "availability_zone", "region", "telemetry_agent"]
#: An interface by the name its device gives it. That name is stored.
INTERFACE_NAME = "interface"
#: The same interface by ACEX's identity of it, as the configuration model has it. Not stored: the server resolves
#: them from the name through the node's driver, so that a port is the same port in metrics and in configuration.
INTERFACE_IDENTITY = ["interface_type", "stack_index", "module_index", "interface_index"]
#: Labels whose values are whole numbers. Tags are text in the store, so `05` is normalized to `5`.
NUMERIC_LABELS = {"node_id", "stack_index", "module_index", "interface_index"}

# IF-MIB's values, so that an SNMP binding needs no mapping for them.
OPER_STATES = {
    1: "up",
    2: "down",
    3: "testing",
    4: "unknown",
    5: "dormant",
    6: "not_present",
    7: "lower_layer_down",
}
ADMIN_STATES = {1: "up", 2: "down", 3: "testing"}
# Ordered by severity, so that `max` over a node's fans is the worst of them.
COMPONENT_STATES = {0: "not_present", 1: "ok", 2: "unknown", 3: "warning", 4: "critical", 5: "failed"}

GAUGE, COUNTER, STATE = MetricKind.gauge, MetricKind.counter, MetricKind.state

# The counters of an interface: name, unit and what each counts.
INTERFACE_COUNTERS = [
    ("in_octets", "bytes", "Bytes received."),
    ("out_octets", "bytes", "Bytes sent."),
    ("in_unicast_packets", "packets", "Unicast packets received."),
    ("out_unicast_packets", "packets", "Unicast packets sent."),
    ("in_multicast_packets", "packets", "Multicast packets received."),
    ("out_multicast_packets", "packets", "Multicast packets sent."),
    ("in_broadcast_packets", "packets", "Broadcast packets received."),
    ("out_broadcast_packets", "packets", "Broadcast packets sent."),
    ("in_discards", "packets", "Packets received without error but dropped, e.g. for lack of buffer."),
    ("out_discards", "packets", "Packets dropped without error before being sent."),
    ("in_unknown_protocols", "packets", "Packets received for a protocol the node does not run."),
    ("in_errors", "errors", "Packets received with an error."),
    ("out_errors", "errors", "Packets that could not be sent because of an error."),
    ("fcs_errors", "errors", "Frames received with a bad checksum (CRC)."),
    ("alignment_errors", "errors", "Frames received that are not a whole number of bytes."),
    ("symbol_errors", "errors", "Times the physical layer received an invalid symbol."),
    ("frame_too_long", "errors", "Frames received longer than the largest allowed."),
    ("late_collisions", "errors", "Collisions detected late in a frame: often a duplex mismatch."),
]

DEFINITIONS = [
    MetricDefinition(
        name="reachability.latency", unit="ms", kind=GAUGE, description="Round-trip time of a ping to the node."
    ),
    MetricDefinition(
        name="reachability.jitter", unit="ms", kind=GAUGE, description="Standard deviation of the round-trip time."
    ),
    MetricDefinition(
        name="reachability.packet_loss", unit="percent", kind=GAUGE, description="Share of pings left unanswered."
    ),
    MetricDefinition(name="system.uptime", unit="s", kind=GAUGE, description="Time since the node last started."),
    MetricDefinition(
        name="system.cpu_utilization",
        unit="percent",
        kind=GAUGE,
        labels=["cpu"],
        description="How busy one of the node's CPUs is. Folded without `group_by`, the mean of them.",
    ),
    MetricDefinition(
        name="system.memory_used", unit="bytes", kind=GAUGE, labels=["pool"], description="Memory in use, per pool."
    ),
    MetricDefinition(
        name="system.memory_free", unit="bytes", kind=GAUGE, labels=["pool"], description="Memory free, per pool."
    ),
    MetricDefinition(
        name="system.memory_utilization",
        unit="percent",
        kind=GAUGE,
        description="Share of the node's memory in use, for a node that gives its memory as a share, not in bytes.",
    ),
    MetricDefinition(
        name="hardware.fan_status",
        kind=STATE,
        labels=["component"],
        states=COMPONENT_STATES,
        description="State of a fan; ordered by severity, so the maximum is the worst.",
    ),
    MetricDefinition(
        name="hardware.psu_status",
        kind=STATE,
        labels=["component"],
        states=COMPONENT_STATES,
        description="State of a power supply; ordered by severity, so the maximum is the worst.",
    ),
    # A node's health, summed up by the telemetry agent that collects it: what in it is in a bad state now. Above a
    # node, places count their nodes by these, and never read the interfaces themselves.
    MetricDefinition(
        name="health.unreachable",
        kind=GAUGE,
        description="1 when the node answered none of the agent's last pings, else 0. Summed, the nodes down.",
        summary_of=["reachability.packet_loss"],
    ),
    MetricDefinition(
        name="health.interfaces_down",
        unit="interfaces",
        kind=GAUGE,
        description="Interfaces enabled but not up.",
        summary_of=["interface.oper_status", "interface.admin_status"],
    ),
    MetricDefinition(
        name="health.interfaces_discarding",
        unit="interfaces",
        kind=GAUGE,
        description="Interfaces that discarded packets since the agent's last summary.",
        summary_of=["interface.in_discards", "interface.out_discards"],
    ),
    MetricDefinition(
        name="health.interfaces_erroring",
        unit="interfaces",
        kind=GAUGE,
        description="Interfaces that received or sent errors since the agent's last summary.",
        summary_of=["interface.in_errors", "interface.out_errors"],
    ),
    MetricDefinition(
        name="health.interfaces_hot",
        unit="interfaces",
        kind=GAUGE,
        description="Interfaces whose traffic in or out is above 80 % of their speed.",
        summary_of=["interface.in_octets", "interface.out_octets", "interface.speed"],
    ),
    MetricDefinition(
        name="health.interfaces_flapping",
        unit="interfaces",
        kind=GAUGE,
        description="Interfaces whose oper status changed since the agent's last summary.",
        summary_of=["interface.oper_status"],
    ),
    MetricDefinition(
        name="health.interfaces",
        unit="interfaces",
        kind=GAUGE,
        description="Interfaces measured in the agent's last summary: what the interface flags are counted among.",
        summary_of=["interface.oper_status", "interface.in_octets", "interface.in_errors", "interface.in_discards"],
    ),
    MetricDefinition(
        name="health.components",
        unit="components",
        kind=GAUGE,
        description="Fans and power supplies measured in the agent's last summary: what their flag is counted among.",
        summary_of=["hardware.fan_status", "hardware.psu_status"],
    ),
    MetricDefinition(
        name="health.components_not_ok",
        unit="components",
        kind=GAUGE,
        description="Fans and power supplies in a worse state than ok.",
        summary_of=["hardware.fan_status", "hardware.psu_status"],
    ),
    *[
        MetricDefinition(name=f"interface.{name}", unit=unit, kind=COUNTER, interface=True, description=description)
        for name, unit, description in INTERFACE_COUNTERS
    ],
    MetricDefinition(
        name="interface.speed", unit="Mbit/s", kind=GAUGE, interface=True, description="The interface's speed."
    ),
    MetricDefinition(
        name="interface.oper_status",
        kind=STATE,
        interface=True,
        states=OPER_STATES,
        description="Whether the interface can pass traffic.",
    ),
    MetricDefinition(
        name="interface.admin_status",
        kind=STATE,
        interface=True,
        states=ADMIN_STATES,
        description="Whether the interface is enabled.",
    ),
    MetricDefinition(
        name="interface.in_utilization",
        unit="percent",
        kind=GAUGE,
        interface=True,
        description="Received traffic as a share of the interface's speed.",
        derivation=Utilization(counter="interface.in_octets", speed="interface.speed"),
    ),
    MetricDefinition(
        name="interface.out_utilization",
        unit="percent",
        kind=GAUGE,
        interface=True,
        description="Sent traffic as a share of the interface's speed.",
        derivation=Utilization(counter="interface.out_octets", speed="interface.speed"),
    ),
]

#: What a value from a fixed set can be folded with: an average of two states is no state.
STATE_AGGREGATES = {Aggregate.min, Aggregate.max, Aggregate.last, Aggregate.count}


class MetricCatalog:
    """The metrics, by name. Built from `DEFINITIONS` unless given others, and checked when built."""

    def __init__(self, definitions: Iterable[MetricDefinition] = DEFINITIONS):
        self._by_name: dict[str, MetricDefinition] = {}
        for definition in definitions:
            if definition.name in self._by_name:
                raise ValueError(f"metric {definition.name!r} is defined twice")
            self._by_name[definition.name] = definition
        for definition in self:
            self._check_definition(definition)

    def __iter__(self) -> Iterator[MetricDefinition]:
        return iter(self._by_name.values())

    def __len__(self) -> int:
        return len(self._by_name)

    def get(self, name: str) -> MetricDefinition | None:
        return self._by_name.get(name)

    def sources_of(self, definition: MetricDefinition) -> list[str]:
        """The metrics a metric comes from: those it is summed up or derived from, or itself."""
        if definition.summary_of:
            return list(definition.summary_of)
        if definition.derivation is not None:
            return [definition.derivation.counter, definition.derivation.speed]
        return [definition.name]

    def is_collected(self, definition: MetricDefinition, collected: set[str]) -> bool:
        """Whether a metric is there, given the metrics collected: a summary of any of its sources, a derived metric
        of all of them."""
        sources = set(self.sources_of(definition))
        return bool(sources & collected) if definition.summary_of else sources <= collected

    def labels_of(self, definition: MetricDefinition) -> list[str]:
        """Every label a query of the metric may filter or group on."""
        interface = [INTERFACE_NAME, *INTERFACE_IDENTITY] if definition.interface else []
        return COMMON_LABELS + interface + definition.labels

    def stored_labels_of(self, definition: MetricDefinition) -> list[str]:
        """The labels the store has as tags: all of them but the interface identity, which is resolved."""
        return [label for label in self.labels_of(definition) if label not in INTERFACE_IDENTITY]

    def unit_of(self, definition: MetricDefinition, query: MetricQuery) -> str | None:
        """The unit of the answer to a query: the metric's, in bits when asked, per second for a rate."""
        unit = "bits" if query.unit == "bits" else definition.unit
        return f"{unit}/s" if query.transform is Transform.rate and unit else unit

    def problems(self, query: MetricQuery) -> list[str]:
        """What is wrong with a query against this catalog; nothing for one the server can answer."""
        definition = self.get(query.metric)
        if definition is None:
            return [f"there is no metric {query.metric!r}"]
        name, kind = query.metric, definition.kind
        problems = self.label_problems(definition, query.group_by, query.filter)
        if kind is MetricKind.counter and query.transform is None:
            problems.append(f"{name} is a counter; read it as a rate or an increase")
        if kind is not MetricKind.counter and query.transform is not None:
            problems.append(f"{query.transform} is for counters, and {name} is a {kind}")
        if query.unit == "bits" and definition.unit != "bytes":
            problems.append(f"bits are for metrics counted in bytes, and {name} is in {definition.unit or 'no unit'}")
        if kind is MetricKind.state:
            folded = {query.aggregate, query.series_aggregate} - STATE_AGGREGATES
            if folded:
                names = ", ".join(sorted(folded))
                problems.append(f"{name} is a state; it is folded with min, max, last or count, not {names}")
        return problems

    def label_problems(
        self, definition: MetricDefinition, labels: list[str], filter: dict[str, list[str]]
    ) -> list[str]:
        """What is wrong with the labels of a query of the metric: labels it has not, numbers that are not."""
        known = set(self.labels_of(definition))
        problems = [f"{definition.name} has no label {label!r}" for label in [*filter, *labels] if label not in known]
        problems += [
            f"{label} is a whole number, not {value!r}"
            for label, values in filter.items()
            if label in NUMERIC_LABELS
            for value in values
            if not value.strip().isdigit()
        ]
        return problems

    def normalized(self, query: MetricQuery) -> MetricQuery:
        """The query with its numeric filter values as the store has them: `05` and ` 5` are `5`."""
        filters = {
            label: [str(int(v)) if label in NUMERIC_LABELS and v.strip().isdigit() else v for v in values]
            for label, values in query.filter.items()
        }
        return query.model_copy(update={"filter": filters})

    def _check_definition(self, definition: MetricDefinition) -> None:
        if definition.states and definition.kind is not MetricKind.state:
            raise ValueError(f"{definition.name} has states but is a {definition.kind}")
        if definition.kind is MetricKind.state and not definition.states:
            raise ValueError(f"{definition.name} is a state without states")
        if definition.summary_of and definition.derivation is not None:
            raise ValueError(f"{definition.name} is either summed up or derived, not both")
        for source in definition.summary_of:
            found = self.get(source)
            if found is None or not found.bound:
                raise ValueError(
                    f"{definition.name} is summed up from {source!r}, which is no metric read from devices"
                )
        derivation = definition.derivation
        if derivation is not None:
            counter, speed = self.get(derivation.counter), self.get(derivation.speed)
            if counter is None or counter.kind is not MetricKind.counter:
                raise ValueError(f"{definition.name} is derived from {derivation.counter!r}, which is no counter")
            if speed is None or speed.kind is not MetricKind.gauge:
                raise ValueError(f"{definition.name} is derived from {derivation.speed!r}, which is no gauge")
