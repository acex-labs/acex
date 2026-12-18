"""Each node's health is summed up by the telemetry agent that collects it: one `[[aggregators.starlark]]` per agent,
when it collects something a health flag is summed up from."""

import tomllib

from acex.observability.components.health import HealthSummary
from acex_devkit.metrics import MetricCatalog
from test_telemetry_canonical import Db, config_of

CATALOG = MetricCatalog()


class Writes:
    """A component that writes the metrics named."""

    def __init__(self, *metrics: str):
        self._metrics = set(metrics)

    def metrics(self) -> set[str]:
        return self._metrics


def test_an_agent_that_pings_sums_up_its_nodes_once_whatever_their_number():
    db = Db()
    nodes = [db.add_node("sw1", "192.0.2.1"), db.add_node("sw2", "192.0.2.2")]
    config = config_of(db, db.add_agent("probe", nodes, ["icmp"]))

    assert config.count("[[aggregators.starlark]]") == 1
    aggregator = tomllib.loads(config)["aggregators"]["starlark"][0]
    assert aggregator["period"] == "60s" and aggregator["drop_original"] is False
    assert aggregator["namepass"] == ["hardware", "interface", "reachability"]
    assert 'Metric("health")' in aggregator["source"]


def test_an_agent_that_collects_nothing_a_flag_is_summed_up_from_has_no_aggregator():
    """Uptime alone is no source of a node's health, nor is a syslog listener."""
    db = Db()
    config = config_of(db, db.add_agent("a", [db.add_node("sw1", "192.0.2.1")], ["syslog_rfc5424"]))

    assert "aggregators.starlark" not in config
    assert not HealthSummary.needed([Writes("system.uptime")])


def test_an_agent_polling_snmp_sums_up_its_interfaces():
    """The interfaces are bound from standard MIBs for every platform, so SNMP alone is a source of health."""
    db = Db()
    config = config_of(db, db.add_agent("a", [db.add_node("sw1", "192.0.2.1")], ["snmp"]))

    assert config.count("[[aggregators.starlark]]") == 1


def test_the_sources_are_those_the_catalog_sums_up_from():
    sources = HealthSummary.sources()

    assert {
        "reachability.packet_loss",
        "interface.oper_status",
        "interface.in_discards",
        "hardware.fan_status",
    } <= sources
    assert sources == {s for d in CATALOG if d.summary_of for s in d.summary_of}
    assert HealthSummary.needed([Writes("system.uptime"), Writes("interface.in_errors")])


def test_the_script_writes_a_flag_only_for_what_was_seen_and_tags_the_row_as_a_summary():
    """A node only pinged gets `unreachable` and no interface flag that would read as all well."""
    script = HealthSummary.script()

    assert 'row.tags["source"] = "summary"' in script
    assert "if seen.get(kind):" in script and 'if node["loss"] != None:' in script
    assert "HOT = 0.8" in script and "__HOT__" not in script and "__MEASUREMENT__" not in script
    assert "'''" not in script  # inlined as a TOML literal string


def test_the_row_tells_what_the_flags_are_counted_among():
    """How many interfaces and components were measured, so that a place with no flag raised reads "0 of N"."""
    script = HealthSummary.script()

    assert 'found["interfaces"] = len(interfaces)' in script
    assert 'found["components"] = len(node["components"])' in script
    assert CATALOG.get("health.interfaces").unit == "interfaces"
    assert CATALOG.get("health.components").unit == "components"
    assert CATALOG.is_collected(CATALOG.get("health.interfaces"), {"interface.in_errors"})
    assert not CATALOG.is_collected(CATALOG.get("health.components"), {"interface.in_errors"})
