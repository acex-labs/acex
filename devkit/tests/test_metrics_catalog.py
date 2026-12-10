"""The catalog of metrics, and what a query about one may ask."""

import pytest
from acex_devkit.metrics import COMMON_LABELS, INTERFACE_LABELS, MetricCatalog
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

    assert domains == {"reachability", "system", "hardware", "interface"}
    assert CATALOG.get("reachability.latency").unit == "ms"
    assert CATALOG.get("nothing.like.this") is None


def test_an_interface_metric_has_the_interface_by_name_and_by_identity():
    labels = CATALOG.labels_of(CATALOG.get("interface.in_errors"))

    assert labels == COMMON_LABELS + INTERFACE_LABELS
    assert {"availability_zone", "region", "interface", "interface_index"} <= set(labels)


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


def test_rate_is_for_counters():
    assert problems(metric="system.uptime", transform="rate") == ["rate is for counters, and system.uptime is a gauge"]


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
    query = MetricQuery(metric="interface.in_utilization", mode="instant", order_by="-value", limit=10)

    assert (query.order_by, query.limit) == ("-value", 10)


def test_a_batch_has_at_least_one_query():
    with pytest.raises(ValidationError):
        MetricsQueryRequest(queries=[])
