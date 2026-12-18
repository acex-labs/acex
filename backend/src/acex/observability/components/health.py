"""A node's health, summed up by the telemetry agent that collects it.

Each period the agent's telegraf writes one row per node to the measurement `health`: the `health.*` metrics of the
catalog, counted from what it collected of the node in the period. The levels above a node read these rows, one per
node, rather than every interface of the network; the work is spread over the agents.

A flag is written only when what it is summed up from was seen for the node in the period. A node that is only pinged
gets `unreachable` and nothing else, so that no flag reads 0, "all is well", for something nobody measures; a store
reading the flag finds it missing, as the catalog's `collected` and the dashboards say. Beside the flags, the row has
how many interfaces and hardware components were measured: what the flags are counted among, so that a place with
none raised can tell "0 of 4 312".
"""

from collections.abc import Iterable

from acex.observability.components.base import TelemetryComponent
from acex_devkit.metrics import MetricCatalog

CATALOG = MetricCatalog()


class HealthSummary:
    """The `[[aggregators.starlark]]` that sums up each node's health, once per agent."""

    MEASUREMENT = "health"
    #: As the agent's interval: a period sees each node about once.
    PERIOD = "60s"
    #: A sample is taken as it starts but may arrive later, when a walk of a large table ends.
    GRACE = "60s"
    #: Traffic above this share of the speed, in or out, is a full link.
    HOT = 0.8

    #: The Starlark run by telegraf. `state` is telegraf's: it holds the period's values per node, and what each
    #: interface had at the end of the period before, to tell a counter that grew and an oper status that changed.
    SCRIPT = """\
NODE_TAGS = ["node", "node_id", "site", "region", "availability_zone", "role", "telemetry_agent"]
COUNTERS = ["in_discards", "out_discards", "in_errors", "out_errors", "in_octets", "out_octets"]
HOT = __HOT__

def add(metric):
    node_id = metric.tags.get("node_id")
    if node_id == None:
        return
    period = state.setdefault("period", {})
    node = period.get(node_id)
    if node == None:
        node = {"tags": {}, "loss": None, "interfaces": {}, "components": {}}
        for key in NODE_TAGS:
            value = metric.tags.get(key)
            if value != None:
                node["tags"][key] = value
        period[node_id] = node
    if metric.name == "reachability":
        if "packet_loss" in metric.fields:
            node["loss"] = metric.fields["packet_loss"]
    elif metric.name == "interface":
        name = metric.tags.get("interface")
        if name == None:
            return
        interface = node["interfaces"].setdefault(name, {"flaps": 0})
        if "oper_status" in metric.fields:
            before = interface.get("oper_status")
            if before == None:
                before = state.setdefault("before", {}).get(node_id + "|" + name, {}).get("oper_status")
            if before != None and before != metric.fields["oper_status"]:
                interface["flaps"] += 1
        for field, value in metric.fields.items():
            interface[field] = value
        if "in_octets" in metric.fields or "out_octets" in metric.fields:
            interface["time"] = metric.time
    elif metric.name == "hardware":
        component = metric.tags.get("component", "")
        for field in ["fan_status", "psu_status"]:
            if field in metric.fields:
                node["components"][component + "|" + field] = metric.fields[field]

def grew(interface, before, field):
    if field not in interface or field not in before:
        return None
    if interface[field] < before[field]:
        return None
    return interface[field] - before[field]

def flags(node_id, node):
    found = {}
    if node["loss"] != None:
        found["unreachable"] = 1 if node["loss"] >= 100 else 0
    befores = state.setdefault("before", {})
    interfaces = node["interfaces"]
    seen = {}
    counts = {"interfaces_down": 0, "interfaces_discarding": 0, "interfaces_erroring": 0,
              "interfaces_hot": 0, "interfaces_flapping": 0}
    for name, interface in interfaces.items():
        before = befores.get(node_id + "|" + name, {})
        if "oper_status" in interface:
            seen["interfaces_down"] = True
            seen["interfaces_flapping"] = True
            if interface["oper_status"] != 1 and interface.get("admin_status", 1) == 1:
                counts["interfaces_down"] += 1
            if interface["flaps"] > 0:
                counts["interfaces_flapping"] += 1
        for kind, fields in [("interfaces_discarding", ["in_discards", "out_discards"]),
                             ("interfaces_erroring", ["in_errors", "out_errors"])]:
            if fields[0] in interface or fields[1] in interface:
                seen[kind] = True
                if any([(grew(interface, before, f) or 0) > 0 for f in fields]):
                    counts[kind] += 1
        if interface.get("speed", 0) > 0 and ("in_octets" in interface or "out_octets" in interface):
            seen["interfaces_hot"] = True
            seconds = (interface.get("time", 0) - before.get("time", 0)) / 1e9 if "time" in before else 0
            if seconds > 0:
                limit = HOT * interface["speed"] * 1000000
                for field in ["in_octets", "out_octets"]:
                    grown = grew(interface, before, field)
                    if grown != None and grown * 8 / seconds > limit:
                        counts["interfaces_hot"] += 1
                        break
        after = dict(before)
        for field in COUNTERS + ["oper_status", "time"]:
            if field in interface:
                after[field] = interface[field]
        befores[node_id + "|" + name] = after
    for kind, count in counts.items():
        if seen.get(kind):
            found[kind] = count
    if interfaces:
        found["interfaces"] = len(interfaces)
    if node["components"]:
        found["components"] = len(node["components"])
        found["components_not_ok"] = len([v for v in node["components"].values() if v > 1])
    return found

def push():
    rows = []
    for node_id, node in state.get("period", {}).items():
        found = flags(node_id, node)
        if not found:
            continue
        row = Metric("__MEASUREMENT__")
        for key, value in node["tags"].items():
            row.tags[key] = value
        row.tags["source"] = "summary"
        for key, value in found.items():
            row.fields[key] = int(value)
        rows.append(row)
    return rows

def reset():
    state["period"] = {}
"""

    @classmethod
    def sources(cls) -> set[str]:
        """The metrics the summary is made from: those of the catalog's `health.*` metrics."""
        return {source for d in CATALOG if d.summary_of for source in d.summary_of}

    @classmethod
    def needed(cls, components: Iterable[TelemetryComponent]) -> bool:
        """Whether an agent collects anything a node's health is summed up from."""
        sources = cls.sources()
        return any(component.metrics() & sources for component in components)

    @classmethod
    def script(cls) -> str:
        return cls.SCRIPT.replace("__HOT__", str(cls.HOT)).replace("__MEASUREMENT__", cls.MEASUREMENT)

    @classmethod
    def render(cls, components: Iterable[TelemetryComponent], period: str | None = None) -> str:
        """The aggregator, or nothing when the agent collects nothing to sum up."""
        components = list(components)
        if not cls.needed(components):
            return ""
        measurements = sorted({source.split(".")[0] for source in cls.sources()})
        names = ", ".join(f'"{m}"' for m in measurements)
        return "\n".join(
            [
                "# Each node's health, summed up per period from what this agent collected of it.",
                "[[aggregators.starlark]]",
                f'  period = "{period or cls.PERIOD}"',
                f'  grace = "{cls.GRACE}"',
                "  drop_original = false",
                f"  namepass = [{names}]",
                f"  source = '''\n{cls.script()}'''",
                "",
            ]
        )
