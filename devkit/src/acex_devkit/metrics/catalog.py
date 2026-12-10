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

#: Every metric has these: where the node is.
COMMON_LABELS = ["node_id", "node", "site", "availability_zone", "region"]
#: An interface by the name its device gives it, and by ACEX's identity of it.
INTERFACE_LABELS = ["interface", "interface_type", "stack_index", "module_index", "interface_index"]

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
    ("in_errors", "packets", "Packets received with an error."),
    ("out_errors", "packets", "Packets that could not be sent because of an error."),
    ("in_discards", "packets", "Packets received without error but dropped, e.g. for lack of buffer."),
    ("out_discards", "packets", "Packets dropped without error before being sent."),
    ("in_unknown_protocols", "packets", "Packets received for a protocol the node does not run."),
    ("fcs_errors", "frames", "Frames received with a bad checksum (CRC)."),
    ("alignment_errors", "frames", "Frames received that are not a whole number of bytes."),
    ("symbol_errors", None, "Times the physical layer received an invalid symbol."),
    ("frame_too_long", "frames", "Frames received longer than the largest allowed."),
    ("late_collisions", None, "Collisions detected late in a frame: often a duplex mismatch."),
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
        name="system.cpu_utilization", unit="percent", kind=GAUGE, description="How busy the node's CPU is."
    ),
    MetricDefinition(name="system.memory_used", unit="bytes", kind=GAUGE, description="Memory in use."),
    MetricDefinition(name="system.memory_free", unit="bytes", kind=GAUGE, description="Memory free."),
    MetricDefinition(
        name="system.temperature",
        unit="celsius",
        kind=GAUGE,
        labels=["sensor"],
        description="Temperature of one of the node's sensors.",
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
    *[
        MetricDefinition(
            name=f"interface.{name}", unit=unit, kind=COUNTER, labels=INTERFACE_LABELS, description=description
        )
        for name, unit, description in INTERFACE_COUNTERS
    ],
    MetricDefinition(
        name="interface.speed",
        unit="Mbit/s",
        kind=GAUGE,
        labels=INTERFACE_LABELS,
        description="The interface's speed.",
    ),
    MetricDefinition(
        name="interface.oper_status",
        kind=STATE,
        labels=INTERFACE_LABELS,
        states=OPER_STATES,
        description="Whether the interface can pass traffic.",
    ),
    MetricDefinition(
        name="interface.admin_status",
        kind=STATE,
        labels=INTERFACE_LABELS,
        states=ADMIN_STATES,
        description="Whether the interface is enabled.",
    ),
    MetricDefinition(
        name="interface.in_utilization",
        unit="percent",
        kind=GAUGE,
        labels=INTERFACE_LABELS,
        description="Received traffic as a share of the interface's speed.",
        derivation=Utilization(counter="interface.in_octets", speed="interface.speed"),
    ),
    MetricDefinition(
        name="interface.out_utilization",
        unit="percent",
        kind=GAUGE,
        labels=INTERFACE_LABELS,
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

    def labels_of(self, definition: MetricDefinition) -> list[str]:
        return COMMON_LABELS + definition.labels

    def problems(self, query: MetricQuery) -> list[str]:
        """What is wrong with a query against this catalog; nothing for one the server can answer."""
        definition = self.get(query.metric)
        if definition is None:
            return [f"there is no metric {query.metric!r}"]
        labels = set(self.labels_of(definition))
        problems = [
            f"{query.metric} has no label {label!r}"
            for label in [*query.filter, *query.group_by]
            if label not in labels
        ]
        if query.transform is Transform.rate and definition.kind is not MetricKind.counter:
            problems.append(f"rate is for counters, and {query.metric} is a {definition.kind}")
        if definition.kind is MetricKind.state:
            folded = {query.aggregate, query.series_aggregate} - STATE_AGGREGATES
            if folded:
                names = ", ".join(sorted(folded))
                problems.append(f"{query.metric} is a state; it is folded with min, max, last or count, not {names}")
        return problems

    def _check_definition(self, definition: MetricDefinition) -> None:
        if definition.states and definition.kind is not MetricKind.state:
            raise ValueError(f"{definition.name} has states but is a {definition.kind}")
        if definition.kind is MetricKind.state and not definition.states:
            raise ValueError(f"{definition.name} is a state without states")
        derivation = definition.derivation
        if derivation is not None:
            counter, speed = self.get(derivation.counter), self.get(derivation.speed)
            if counter is None or counter.kind is not MetricKind.counter:
                raise ValueError(f"{definition.name} is derived from {derivation.counter!r}, which is no counter")
            if speed is None or speed.kind is not MetricKind.gauge:
                raise ValueError(f"{definition.name} is derived from {derivation.speed!r}, which is no gauge")
