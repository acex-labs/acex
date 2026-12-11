"""Which source collects each metric of a node: one, so that nothing is collected twice and reading never merges."""

from collections.abc import Iterable

from acex_devkit.metrics.binding import Binding, BindingCatalog, MetricSource, NodePlatform


class SourceResolver:
    """Picks, per node and metric, the first source in `PREFERENCE` that the agent may use and that has a rule for
    the node's platform: streamed telemetry before polling."""

    PREFERENCE = [MetricSource.mdt, MetricSource.snmp, MetricSource.icmp]

    def __init__(self, bindings: BindingCatalog | None = None):
        self.bindings = bindings or BindingCatalog()

    def source_of(self, metric: str, platform: NodePlatform, sources: Iterable[MetricSource]) -> MetricSource | None:
        allowed = set(sources)
        return next(
            (
                source
                for source in self.PREFERENCE
                if source in allowed and self.bindings.binding(metric, source, platform) is not None
            ),
            None,
        )

    def plan(self, platform: NodePlatform, sources: Iterable[MetricSource]) -> dict[MetricSource, dict[str, Binding]]:
        """Per source, the metrics it collects from a node of the platform and the rule for each."""
        allowed = list(sources)
        plan: dict[MetricSource, dict[str, Binding]] = {}
        for metric, _ in self.bindings:
            source = self.source_of(metric, platform, allowed)
            if source is not None:
                plan.setdefault(source, {})[metric] = self.bindings.binding(metric, source, platform)
        return plan
