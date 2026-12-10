"""The generated Grafana dashboards: one per domain, of the metrics that are collected, each panel read the way its
metric's definition says and from where the telemetry writes it."""

import json
import re
from types import SimpleNamespace

import pytest
from acex.observability.components.base import NodeTarget
from acex.observability.components.icmp_ping import IcmpPingTelemetry
from acex.observability.components.snmp import SnmpTelemetry
from acex.observability.renderers.grafana.dashboards import CATALOG, DASHBOARDS, Collected
from acex.observability.renderers.grafana.renderer import GrafanaRenderer
from acex.observability.renderers.telegraf import render_inputs
from acex_devkit.metrics import BindingCatalog, MetricSource, NodePlatform, SnmpBinding

BINDINGS = BindingCatalog()
PING = {
    name: BINDINGS.binding(name, MetricSource.icmp, NodePlatform())
    for name in ("reachability.latency", "reachability.jitter", "reachability.packet_loss")
}
UPTIME = {"system.uptime": BINDINGS.binding("system.uptime", MetricSource.snmp, NodePlatform())}
IF_X_TABLE, IF_TABLE = "1.3.6.1.2.1.31.1.1", "1.3.6.1.2.1.2.2"
INTERFACES = {
    "interface.in_octets": SnmpBinding(
        table=IF_X_TABLE, oid=f"{IF_X_TABLE}.1.6", labels={"interface": f"{IF_X_TABLE}.1.1"}
    ),
    "interface.oper_status": SnmpBinding(
        table=IF_TABLE, oid=f"{IF_TABLE}.1.8", labels={"interface": f"{IF_TABLE}.1.2"}
    ),
}
FAN_TABLE = "1.3.6.1.4.1.9.9.13.1.4"
FANS = {
    "hardware.fan_status": SnmpBinding(
        table=FAN_TABLE,
        oid=f"{FAN_TABLE}.1.3",
        labels={"component": f"{FAN_TABLE}.1.2"},
        states={1: "ok", 2: "warning", 3: "critical", 4: "failed", 5: "not_present"},
    )
}


def target(node_id=1, hostname="got-sw-1", **places) -> NodeTarget:
    return NodeTarget(node_id=node_id, hostname=hostname, target_ip="192.0.2.1", site="got", **places)


def collecting(*components):
    """A registry whose agents collect these components."""
    return SimpleNamespace(collected=lambda: list(components))


def render(uid: str, *components) -> dict:
    return GrafanaRenderer(collecting(*components)).get_dashboard(uid)


def everything() -> list:
    return [
        IcmpPingTelemetry(target(), PING),
        SnmpTelemetry(target(), "system", UPTIME),
        SnmpTelemetry(target(), "interface", INTERFACES),
        SnmpTelemetry(target(), "hardware", FANS),
    ]


def queries(dashboard) -> list[str]:
    found = [t["query"] for panel in dashboard["panels"] for t in panel["targets"]]
    return found + [v["query"] for v in dashboard["templating"]["list"]]


def by_title(dashboard) -> dict[str, dict]:
    return {panel["title"]: panel for panel in dashboard["panels"]}


def should_show_metrics_of_the_catalog_that_are_collected_rather_than_derived():
    for dashboard in DASHBOARDS.values():
        for metric in dashboard.metrics():
            definition = CATALOG.get(metric)
            assert definition is not None, metric
            assert definition.derivation is None, metric
            assert metric.startswith(f"{dashboard.domain}."), metric


def should_offer_no_dashboard_when_nothing_is_collected():
    renderer = GrafanaRenderer(collecting())
    assert renderer.list_dashboards() == []
    with pytest.raises(Exception) as refused:
        renderer.get_dashboard("acex-system")
    assert refused.value.status_code == 404
    assert "system.uptime" in refused.value.detail


def should_offer_the_dashboards_of_the_domains_that_are_collected():
    listed = GrafanaRenderer(collecting(IcmpPingTelemetry(target(), PING))).list_dashboards()
    assert listed == [{"uid": "acex-reachability", "title": "ACEX — Reachability"}]
    uids = {d["uid"] for d in GrafanaRenderer(collecting(*everything())).list_dashboards()}
    assert uids == {"acex-reachability", "acex-system", "acex-interfaces", "acex-hardware"}


def should_refuse_an_unknown_dashboard():
    with pytest.raises(Exception) as refused:
        GrafanaRenderer(collecting(*everything())).get_dashboard("acex-icmp-overview")
    assert refused.value.status_code == 404


def should_show_only_the_panels_of_metrics_that_are_collected():
    dashboard = render("acex-system", SnmpTelemetry(target(), "system", UPTIME))
    titles = set(by_title(dashboard))
    assert {"Uptime", "Uptime by node", "Shortest uptime", "Samples received"} <= titles
    assert not titles & {"CPU", "Memory used", "Top 10 — busiest CPUs"}
    assert "1 node(s)" in dashboard["description"]


def should_read_each_metric_from_its_domain_and_field():
    for uid in DASHBOARDS:
        dashboard = render(uid, *everything())
        domain = DASHBOARDS[uid].domain
        assert {m for q in queries(dashboard) for m in re.findall(r'FROM "([^"]+)"', q)} == {domain}
        written = {f"{domain}.{f}" for c in everything() for f in [m.split(".", 1)[1] for m in c.metrics()]}
        for query in queries(dashboard):
            fields = re.findall(r'(?:mean|max|last|count)\("([^"]+)"\)', query)
            for field in [f for f in fields if f != "v"]:  # `v` is a subquery's value
                assert f"{domain}.{field}" in written, query


def should_read_a_counter_of_bytes_as_bits_per_second_per_interface():
    dashboard = render("acex-interfaces", SnmpTelemetry(target(), "interface", INTERFACES))
    traffic = by_title(dashboard)["Traffic in"]
    query = traffic["targets"][0]["query"]
    assert 'non_negative_derivative(last("in_octets"), 1s) * 8' in query
    assert 'GROUP BY time($__interval), "node", "interface" fill(null)' in query
    assert traffic["targets"][0]["alias"] == "$tag_node $tag_interface"
    assert traffic["fieldConfig"]["defaults"]["unit"] == "bps"
    assert "interface" in {v["name"] for v in dashboard["templating"]["list"]}
    assert '"interface" =~ /^($interface)$/' in query


def should_show_a_state_by_the_catalogs_names_for_its_values_the_worst_of_a_bucket():
    dashboard = render("acex-hardware", SnmpTelemetry(target(), "hardware", FANS))
    fans = by_title(dashboard)["Fans"]
    assert fans["type"] == "state-timeline"
    assert 'max("fan_status")' in fans["targets"][0]["query"]
    assert fans["targets"][0]["alias"] == "$tag_node $tag_component"
    options = fans["fieldConfig"]["defaults"]["mappings"][0]["options"]
    states = CATALOG.get("hardware.fan_status").states
    assert {int(value): o["text"] for value, o in options.items()} == states
    assert options["1"]["color"] == "green" and options["5"]["color"] == "red"
    not_ok = by_title(dashboard)["Fans not ok"]["targets"][0]["query"]
    assert not_ok.endswith('WHERE "v" > 1')
    assert "Power supplies" not in by_title(dashboard)


def should_select_by_the_places_the_nodes_have_and_by_agent():
    plain = render("acex-reachability", IcmpPingTelemetry(target(), PING))
    assert [v["name"] for v in plain["templating"]["list"]] == ["site", "node", "telemetry_agent"]
    placed = render("acex-reachability", IcmpPingTelemetry(target(region="EMEA", availability_zone="az1"), PING))
    variables = placed["templating"]["list"]
    assert [v["name"] for v in variables] == ["region", "availability_zone", "site", "node", "telemetry_agent"]
    assert all(v["allValue"] == ".*" for v in variables)  # "All" matches a node without the tag too
    # A node without a region would otherwise be an empty choice.
    assert variables[0]["query"] == 'SHOW TAG VALUES FROM "reachability" WITH KEY = "region" WHERE "region" != \'\''
    assert variables[2]["query"].endswith(
        'AND "region" =~ /^($region)$/ AND "availability_zone" =~ /^($availability_zone)$/'
    )
    for query in queries(placed)[: -len(variables)]:
        assert '"telemetry_agent" =~ /^($telemetry_agent)$/' in query


def should_read_uptime_in_seconds_as_the_input_converts_it():
    node = SnmpTelemetry(target(), "system", UPTIME)
    assert 'conversion = "float(2)"' in render_inputs([node])  # TimeTicks are hundredths of a second
    panels = by_title(render("acex-system", node))
    assert panels["Uptime by node"]["targets"][0]["query"].startswith('SELECT last("uptime") AS "v" FROM "system"')
    assert panels["Uptime"]["fieldConfig"]["defaults"]["unit"] == "s"
    assert panels["Shortest uptime"]["targets"][0]["query"].startswith('SELECT min("v") FROM (SELECT last("uptime")')


def should_count_the_nodes_that_answer():
    panels = by_title(render("acex-reachability", IcmpPingTelemetry(target(), PING)))
    measured = panels["Nodes measured"]["targets"][0]["query"]
    responding = panels["Nodes responding"]["targets"][0]["query"]
    assert 'WHERE time > now() - 5m AND "region"' not in measured  # no region variable without regions
    assert measured.startswith('SELECT count("v") FROM (SELECT last("packet_loss") AS "v" FROM "reachability"')
    assert responding == f'{measured} WHERE "v" < 100'


def should_bucket_no_finer_than_the_polling_interval():
    dashboard = render("acex-system", SnmpTelemetry(target(), "system", UPTIME))
    assert {p["interval"] for p in dashboard["panels"] if p["title"] != "Samples received"} == {"1m"}
    samples = by_title(dashboard)["Samples received"]
    assert samples["interval"] == "5m"
    assert "fill(0)" in samples["targets"][0]["query"]


@pytest.mark.parametrize("uid", sorted(DASHBOARDS))
def should_lay_out_panels_without_overlap_inside_24_columns(uid):
    panels = render(uid, *everything())["panels"]
    assert len({p["id"] for p in panels}) == len(panels)
    taken = set()
    for p in panels:
        g = p["gridPos"]
        assert g["x"] >= 0 and g["x"] + g["w"] <= 24
        cells = {(x, y) for x in range(g["x"], g["x"] + g["w"]) for y in range(g["y"], g["y"] + g["h"])}
        assert not cells & taken, p["title"]
        taken |= cells


@pytest.mark.parametrize("uid", sorted(DASHBOARDS))
def should_be_plain_json_that_grafana_can_import(uid):
    dashboard = render(uid, *everything())
    assert json.loads(json.dumps(dashboard)) == dashboard
    assert dashboard["uid"] == uid and dashboard["editable"] is False
    assert {p["datasource"]["uid"] for p in dashboard["panels"]} == {"acex-influxdb-0"}


def should_show_a_bar_for_every_series_in_the_ranked_panels():
    """A bar gauge that does not show each value reduces the table to its last row and draws one bar."""
    ranked = [p for uid in DASHBOARDS for p in render(uid, *everything())["panels"] if p["type"] == "bargauge"]
    assert ranked
    assert all(p["options"]["reduceOptions"]["values"] is True for p in ranked)


def should_know_the_nodes_and_labels_each_metric_is_collected_with():
    collected = Collected(
        [IcmpPingTelemetry(target(1), PING), IcmpPingTelemetry(target(2, "sto-sw-1", region="EMEA"), PING)]
    )
    assert collected.nodes["reachability.latency"] == {1, 2}
    assert "system.uptime" not in collected.nodes
    assert {"node", "site", "region", "source"} <= collected.labels
