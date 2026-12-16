"""The catalog of metrics, and what a query about one may ask."""

import pytest
from acex_devkit.metrics import COMMON_LABELS, INTERFACE_IDENTITY, MetricCatalog
from acex_devkit.models.metrics import (
    MetricDefinition,
    MetricKind,
    MetricQuery,
    MetricsQueryRequest,
    QueryMode,
    Utilization,
)
from pydantic import ValidationError

CATALOG = MetricCatalog()


def problems(**query) -> list[str]:
    return CATALOG.problems(MetricQuery(**query))


# ── the catalog ───────────────────────────────────────────────────────────────────────────────────────────────


def test_every_domain_of_the_first_version_is_there():
    domains = {d.name.split(".")[0] for d in CATALOG}

    assert domains == {"reachability", "system", "hardware", "interface", "health"}
    assert CATALOG.get("reachability.latency").unit == "ms"
    assert CATALOG.get("nothing.like.this") is None


def test_every_metric_says_where_the_node_is_and_which_agent_measured_it():
    for definition in CATALOG:
        assert CATALOG.labels_of(definition)[: len(COMMON_LABELS)] == COMMON_LABELS
    assert {"availability_zone", "region", "telemetry_agent"} <= set(COMMON_LABELS)


def test_an_interface_metric_has_the_interface_by_name_and_by_identity():
    definition = CATALOG.get("interface.in_errors")

    assert CATALOG.labels_of(definition) == COMMON_LABELS + ["interface", *INTERFACE_IDENTITY]
    assert "interface_index" not in CATALOG.stored_labels_of(definition)  # resolved through the driver
    assert "interface" in CATALOG.stored_labels_of(definition)


def test_cpu_and_memory_are_listed_per_cpu_and_pool():
    assert CATALOG.get("system.cpu_utilization").labels == ["cpu"]
    assert CATALOG.get("system.memory_used").labels == ["pool"]
    assert CATALOG.get("system.memory_utilization").unit == "percent"
    assert CATALOG.get("system.memory_utilization").labels == []


def test_errors_are_counted_in_errors_and_traffic_in_bytes_or_packets():
    units = {d.name: d.unit for d in CATALOG if d.kind is MetricKind.counter}

    assert units["interface.in_octets"] == "bytes"
    assert units["interface.in_discards"] == "packets"
    assert {units[f"interface.{n}"] for n in ("in_errors", "fcs_errors", "late_collisions")} == {"errors"}


def test_the_states_of_a_component_are_ordered_by_severity():
    states = CATALOG.get("hardware.fan_status").states

    assert [states[v] for v in sorted(states)] == ["not_present", "ok", "unknown", "warning", "critical", "failed"]
    assert CATALOG.get("interface.oper_status").states[2] == "down"


def test_utilization_is_derived_from_a_counter_and_a_speed():
    derivation = CATALOG.get("interface.in_utilization").derivation

    assert (derivation.counter, derivation.speed) == ("interface.in_octets", "interface.speed")


def test_a_name_defined_twice_is_refused():
    twice = [MetricDefinition(name="a.b", kind=MetricKind.gauge, description="")] * 2

    with pytest.raises(ValueError, match="twice"):
        MetricCatalog(twice)


def test_a_state_needs_its_states_and_only_a_state_has_them():
    with pytest.raises(ValueError, match="without states"):
        MetricCatalog([MetricDefinition(name="a.b", kind=MetricKind.state, description="")])
    with pytest.raises(ValueError, match="has states"):
        MetricCatalog([MetricDefinition(name="a.b", kind=MetricKind.gauge, states={1: "up"}, description="")])


def test_a_derivation_must_name_a_counter_and_a_gauge():
    speed = MetricDefinition(name="i.speed", kind=MetricKind.gauge, description="")
    use = MetricDefinition(
        name="i.use", kind=MetricKind.gauge, description="", derivation=Utilization(counter="i.speed", speed="i.speed")
    )

    with pytest.raises(ValueError, match="no counter"):
        MetricCatalog([speed, use])


# ── a query against the catalog ──────────────────────────────────────────────────────────────────────────────


def test_a_query_the_server_can_answer_has_no_problems():
    assert (
        problems(metric="interface.in_octets", transform="rate", filter={"region": ["north"]}, group_by=["node"]) == []
    )


def test_an_unknown_metric_is_a_problem():
    assert problems(metric="interface.nothing") == ["there is no metric 'interface.nothing'"]


def test_a_label_the_metric_has_not_is_a_problem():
    assert problems(metric="reachability.latency", filter={"interface": ["Gi1"]}, group_by=["sensor"]) == [
        "reachability.latency has no label 'interface'",
        "reachability.latency has no label 'sensor'",
    ]


def test_a_counter_is_read_as_a_rate_or_an_increase():
    assert problems(metric="interface.in_errors") == [
        "interface.in_errors is a counter; read it as a rate or an increase"
    ]
    assert problems(metric="system.uptime", transform="rate") == ["rate is for counters, and system.uptime is a gauge"]
    assert problems(metric="interface.in_utilization", transform="increase") == [
        "increase is for counters, and interface.in_utilization is a gauge"  # derived from a rate already
    ]


def test_bits_are_for_metrics_counted_in_bytes():
    assert problems(metric="interface.out_octets", transform="rate", unit="bits") == []
    assert problems(metric="interface.in_errors", transform="increase", unit="bits") == [
        "bits are for metrics counted in bytes, and interface.in_errors is in errors"
    ]


@pytest.mark.parametrize(
    ("query", "unit"),
    [
        ({"metric": "interface.in_octets", "transform": "rate"}, "bytes/s"),
        ({"metric": "interface.in_octets", "transform": "rate", "unit": "bits"}, "bits/s"),
        ({"metric": "interface.in_octets", "transform": "increase", "unit": "bits"}, "bits"),
        ({"metric": "interface.fcs_errors", "transform": "increase"}, "errors"),
        ({"metric": "interface.fcs_errors", "transform": "rate"}, "errors/s"),
        ({"metric": "reachability.latency"}, "ms"),
        ({"metric": "interface.oper_status"}, None),
    ],
)
def test_the_unit_of_an_answer_follows_the_transform_and_bits(query, unit):
    query = MetricQuery(**query)

    assert CATALOG.unit_of(CATALOG.get(query.metric), query) == unit


def test_numeric_labels_take_whole_numbers_and_are_normalized():
    assert problems(metric="system.uptime", filter={"node_id": ["five", "5"]}) == [
        "node_id is a whole number, not 'five'"
    ]

    query = CATALOG.normalized(MetricQuery(metric="system.uptime", filter={"node_id": ["05", " 7"], "site": ["05"]}))

    assert query.filter == {"node_id": ["5", "7"], "site": ["05"]}


def test_a_state_is_not_averaged():
    assert problems(metric="hardware.psu_status", series_aggregate="max", aggregate="last") == []
    assert problems(metric="hardware.psu_status") == [
        "hardware.psu_status is a state; it is folded with min, max, last or count, not mean"
    ]


# ── the shape of a query ──────────────────────────────────────────────────────────────────────────────────────


def test_a_query_has_a_window_of_the_last_hour_by_default():
    query = MetricQuery(metric="reachability.latency")

    assert (query.start, query.end, query.mode, query.include) == ("-1h", "now", QueryMode.range, {"points"})


@pytest.mark.parametrize("start", ["-15m", "now", "2026-12-10T08:00:00+00:00", "2026-12-10"])
def test_a_time_is_relative_or_iso(start):
    assert MetricQuery(metric="m", start=start).start == start


@pytest.mark.parametrize(
    "fields",
    [
        {"start": "yesterday"},
        {"start": "-1 hour"},
        {"step": "1 minute"},
        {"compare_offset": "a week"},
        {"order_by": "value", "limit": 10},  # top N ranks an instant query only
        {"order_by": "name", "mode": "instant"},
        {"max_points": 0},
    ],
)
def test_a_malformed_query_is_refused(fields):
    with pytest.raises(ValidationError):
        MetricQuery(metric="m", **fields)


def test_top_n_is_an_instant_query():
    query = MetricQuery(metric="interface.in_utilization", mode="instant", order_by="-value", limit=10)  # busiest

    assert (query.order_by, query.limit) == ("-value", 10)


def test_a_batch_has_at_least_one_query():
    with pytest.raises(ValidationError):
        MetricsQueryRequest(queries=[])


def test_a_nodes_health_is_summed_up_from_what_is_read_and_is_there_where_any_of_it_is():
    """Above a node, places count their nodes by these flags; a flag is written wherever one of its sources is."""
    down = CATALOG.get("health.interfaces_down")
    assert not down.bound and CATALOG.sources_of(down) == ["interface.oper_status", "interface.admin_status"]
    assert CATALOG.is_collected(down, {"interface.oper_status"})
    assert not CATALOG.is_collected(down, {"reachability.latency"})
    utilization = CATALOG.get("interface.in_utilization")
    assert not CATALOG.is_collected(utilization, {"interface.in_octets"})  # a derived metric needs all it comes from
    assert CATALOG.is_collected(utilization, {"interface.in_octets", "interface.speed"})
    assert CATALOG.is_collected(CATALOG.get("system.uptime"), {"system.uptime"})


def test_a_summary_comes_from_metrics_read_from_devices():
    bad = MetricDefinition(name="health.x", kind=MetricKind.gauge, description="x", summary_of=["no.such"])
    with pytest.raises(ValueError, match="no metric read from devices"):
        MetricCatalog([*CATALOG, bad])
