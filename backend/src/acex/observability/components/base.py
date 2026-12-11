import json
from dataclasses import dataclass, field
from typing import ClassVar

from acex.observability.capability import TelemetryCapability
from acex_devkit.metrics import MetricSource, NodePlatform


@dataclass(frozen=True)
class NodeTarget:
    """A node as telemetry collects it: where to reach it, what it is, and where it stands."""

    node_id: int
    hostname: str
    target_ip: str
    site: str | None = None
    region: str | None = None
    availability_zone: str | None = None
    #: What the node does in the network, `core` or `access`: a large site is summarized per role.
    role: str | None = None
    platform: NodePlatform = field(default_factory=NodePlatform)

    def tags(self) -> dict[str, str]:
        """The labels every metric of the node has, but the telemetry agent's, which the agent adds itself."""
        tags = {"node": self.hostname, "node_id": str(self.node_id)}
        for label in ("site", "region", "availability_zone", "role"):
            if getattr(self, label):
                tags[label] = getattr(self, label)
        return tags


@dataclass(frozen=True)
class TelegrafProcessor:
    """A `[[processors.X]]` block. Blocks alike are rendered once; `node_ids` narrows one to the nodes it is for, and
    the nodes of blocks otherwise alike are joined. A block narrowed to nodes has no `tagpass` of its own: telegraf
    passes a metric that matches any one key of a tagpass, so a second key would widen it to every node."""

    plugin: str
    #: The block's keys; a dict value is a table, a list of dicts an array of tables.
    config: dict
    node_ids: frozenset[int] | None = None

    @property
    def key(self) -> tuple[str, str]:
        return self.plugin, json.dumps(self.config, sort_keys=True)


class TelemetryComponent:
    """
    Intent-driven observability declaration.

    A TelemetryComponent represents one measurable aspect of a target
    (a node, a BGP neighbor, an interface). It binds together three views
    of the same metric so they cannot drift apart:

      - what telegraf needs to do to collect it (`telegraf_input`)
      - the resulting InfluxDB measurement and tag schema (`measurement`, `tags`)
      - the identity used in Grafana queries (`tags`)
      - which TelemetryAgent capability gates collection (`capability`)
      - which node-instance this component belongs to (`target_node`)

    A component that collects metrics of the catalog writes the canonical schema: the measurement is the metric's
    domain, each field the rest of its name, and the tags its labels plus `source`.

    Panels are not produced per component: a dashboard declares its panels by metric, and shows those that some
    component collects (`metrics`).
    """

    kind: ClassVar[str] = ""
    measurement: ClassVar[str] = ""
    capability: ClassVar[TelemetryCapability | None] = None
    source: ClassVar[MetricSource | None] = None

    def target_id(self) -> str:
        """Stable identifier for the target this component observes (e.g. "node:5")."""
        raise NotImplementedError

    def target_node(self) -> int | None:
        """Node-instance id this component belongs to, or None if cross-node."""
        return None

    def tags(self) -> dict[str, str]:
        """Tag set this component contributes to its measurement in InfluxDB."""
        return {}

    def metrics(self) -> set[str]:
        """The metrics of the catalog this component writes, by their full names."""
        return set()

    def telegraf_input(self) -> dict | None:
        """
        Telegraf input plugin block for this component, or None if this
        component piggybacks on something else.

        Shape:
            {
                "plugin": "ping",
                "config": {"urls": ["1.1.1.1"], "count": 3, ...},
                "tags": {"node": "router1", "site": "HQ"},
            }
        """
        return None

    def telegraf_processors(self) -> list[TelegrafProcessor]:
        """The processors that normalize what the input reads: names, values of states."""
        return []
