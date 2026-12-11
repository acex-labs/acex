"""The dashboards ACEX generates: the levels a network is looked at from, and perspectives across them.

They are generated for any network, from a handful of nodes to many thousands, without knowing its shape beforehand:
what is collected decides which panels there are, and the places the nodes are modelled with which levels.
"""

from acex.observability.renderers.grafana.dashboards.base import GeneratedDashboard
from acex.observability.renderers.grafana.dashboards.levels import LEVELS
from acex.observability.renderers.grafana.dashboards.perspectives import PERSPECTIVES
from acex.observability.renderers.grafana.dashboards.signals import CATALOG, Collected, Signal, Signals

#: The dashboards by their UID, which is stable: Grafana knows a dashboard by it.
DASHBOARDS: dict[str, GeneratedDashboard] = {d.uid: d for d in [*LEVELS, *PERSPECTIVES]}

__all__ = ["CATALOG", "DASHBOARDS", "Collected", "GeneratedDashboard", "Signal", "Signals"]
