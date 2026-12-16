"""The generated Grafana dashboards: the levels a network is looked at from and the perspectives across them, each
built from what is collected and from the places the nodes are modelled with."""

import json
import re
from types import SimpleNamespace

import pytest
from acex.observability.components.base import NodeTarget
from acex.observability.components.icmp_ping import IcmpPingTelemetry
from acex.observability.components.snmp import SnmpTelemetry
from acex.observability.renderers.grafana.dashboards import CATALOG, DASHBOARDS, Collected
from acex.observability.renderers.grafana.renderer import GrafanaRenderer
from acex.settings.influxdb import InfluxDBSettings
from acex_devkit.metrics import BindingCatalog, MetricSource, NodePlatform
from acex_devkit.models.platform import OS, Vendor

BINDINGS = BindingCatalog()
PING = {
    name: BINDINGS.binding(name, MetricSource.icmp, NodePlatform())
    for name in ("reachability.latency", "reachability.jitter", "reachability.packet_loss")
}
UPTIME = {"system.uptime": BINDINGS.binding("system.uptime", MetricSource.snmp, NodePlatform())}
ABOVE_A_NODE = ("acex-global", "acex-region", "acex-site")


class Everything:
    """A component that writes every metric of the catalog that is read, as a fleet with all bindings would."""

    def __init__(self, target: NodeTarget):
        self.target = target

    def metrics(self) -> set[str]:
        return {d.name for d in CATALOG if d.derivation is None}

    def tags(self) -> dict[str, str]:
        return self.target.tags()

    def target_node(self) -> int:
        return self.target.node_id


def target(node_id=1, hostname="sto-core-01", site="sto", **places) -> NodeTarget:
    return NodeTarget(node_id=node_id, hostname=hostname, target_ip="192.0.2.1", site=site, **places)


INFLUXDB = InfluxDBSettings(url="http://influx:8181", database="acex", token="t")


def renderer(*components, influxdb=INFLUXDB) -> GrafanaRenderer:
    return GrafanaRenderer(SimpleNamespace(collected=lambda: list(components)), influxdb)


def fleet() -> list:
    return [
        Everything(target(1, region="EMEA", availability_zone="emea-north", role="core")),
        Everything(target(2, "fra-acc-01", "fra", region="EMEA", availability_zone="emea-west", role="access")),
        Everything(target(3, "nyc-core-01", "nyc", region="AMER", role="core")),
    ]


def render(uid: str, *components) -> dict:
    return renderer(*components).get_dashboard(uid)


def queries(dashboard) -> list[str]:
    found = [t["rawSql"] for p in dashboard["panels"] for t in p.get("targets", [])]
    return found + [v["query"]["query"] for v in dashboard["templating"]["list"]]


def titles(dashboard) -> set[str]:
    return {p["title"] for p in dashboard["panels"]}


def by_title(dashboard) -> dict[str, dict]:
    return {p["title"]: p for p in dashboard["panels"]}


def should_offer_nothing_when_nothing_is_collected():
    assert renderer().list_dashboards() == []
    with pytest.raises(Exception) as refused:
        renderer().get_dashboard("acex-global")
    assert refused.value.status_code == 404


def should_offer_every_level_and_perspective_for_a_fleet_with_regions():
    assert {d["uid"] for d in renderer(*fleet()).list_dashboards()} == set(DASHBOARDS)


def should_skip_the_levels_the_network_is_not_modelled_or_measured_with():
    """Without regions there is no region level; without interfaces no interface level."""
    offered = {d["uid"] for d in renderer(IcmpPingTelemetry(target(), PING)).list_dashboards()}
    assert "acex-region" not in offered and "acex-interface" not in offered
    assert {"acex-global", "acex-site", "acex-node"} <= offered


def should_list_the_regions_globally_and_the_sites_when_there_are_none():
    with_regions = by_title(render("acex-global", *fleet()))["Per region"]
    assert with_regions["transformations"][0]["options"]["byField"] == "region"
    assert "/d/acex-region?var-region=${__value.raw}" in json.dumps(with_regions)
    without = by_title(render("acex-global", IcmpPingTelemetry(target(), PING)))["Per site"]
    assert without["transformations"][0]["options"]["byField"] == "site"
    assert "/d/acex-site?var-site=${__value.raw}" in json.dumps(without)


def should_leave_out_the_panels_and_columns_of_what_is_not_collected():
    dashboard = render("acex-global", IcmpPingTelemetry(target(), PING))
    assert "Nodes down" in titles(dashboard)
    assert not titles(dashboard) & {"Nodes with drops", "Hardware faults", "Restarted (24 h)"}
    targets = by_title(dashboard)["Per site"]["targets"]
    names = {name for t in targets for name in re.findall(r'AS "([A-Z][^"]*)"', t["rawSql"])}
    assert {"Down", "Configuration", "Software", "Shadow"} <= names
    assert not names & {"Drops", "Hardware", "Restarted"}


@pytest.mark.parametrize("uid", ABOVE_A_NODE)
def should_flag_interfaces_above_a_node_from_the_health_the_agents_sum_up(uid):
    """Flags go up, comparisons stay down: no level above a node reads the interfaces themselves."""
    read = {m for q in queries(render(uid, *fleet())) for m in re.findall(r'FROM "([^"]+)"', q)}
    assert "health" in read
    assert "interface" not in read


def should_rank_interfaces_on_a_node():
    panels = by_title(render("acex-node", *fleet()))
    traffic = panels["Top 10 — traffic in"]["targets"][0]["rawSql"]
    assert 'lag("in_octets")' in traffic and 'FROM "interface"' in traffic and "* 8" in traffic
    interfaces = panels["Interfaces"]
    assert interfaces["transformations"][0]["options"]["byField"] == "interface"
    assert "/d/acex-interface?var-interface=${__value.raw}" in json.dumps(interfaces)


def should_sum_compliance_as_acex_does():
    """Configuration: compliant items over desired, summed over the nodes. Software: golden and accepted assets over
    those a policy covers. Never a mean of percentages."""
    stats = by_title(render("acex-global", *fleet()))
    configuration = stats["Configuration compliance"]["targets"][0]["rawSql"]
    assert '(sum("configuration_compliant")) * 100.0 / nullif(sum("configuration_desired"), 0)' in configuration
    software = stats["Software compliance"]["targets"][0]["rawSql"]
    assert (
        '(sum("software_golden") + sum("software_accepted")) * 100.0 / '
        'nullif(sum("software_golden") + sum("software_accepted") + sum("software_not_allowed"), 0)'
    ) in software
    # Each node counts once, by its latest values.
    assert "last_value(" in configuration and 'GROUP BY "node"' in configuration


def should_split_changes_by_where_they_come_from():
    dashboard = render("acex-global", *fleet())
    bars = by_title(dashboard)["Changes per region"]
    sources = {re.search(r"\"source\" = '(\w+)'", t["rawSql"]).group(1) for t in bars["targets"]}
    assert sources == {"apply", "shadow", "provision"}
    assert by_title(dashboard)["Through the intent flow"]["targets"][0]["rawSql"].startswith(
        'SELECT avg("via_apply") * 100'
    )


def should_draw_changes_over_the_graphs_of_a_place_but_not_of_the_whole_network():
    assert render("acex-global", *fleet())["annotations"]["list"][0]["enable"] is False
    node = render("acex-node", *fleet())["annotations"]["list"][0]
    assert node["enable"] is True
    query = node["target"]["rawSql"]
    assert "\"node\" = '${node}'" in query and 'FROM "config_change"' in query


def should_select_by_the_places_the_nodes_have():
    variables = render("acex-site", *fleet())["templating"]["list"]
    assert [v["name"] for v in variables] == ["region", "availability_zone", "site"]
    region, zone, site = variables
    assert region["allValue"] == ".*" and site["multi"] is False and "allValue" not in site
    # The values written in the last day, narrowed by the choices before; a node in no zone gives no empty choice.
    assert zone["query"]["query"] == (
        'SELECT DISTINCT "availability_zone" FROM "reachability" WHERE time > now() - INTERVAL \'1 day\' '
        'AND "availability_zone" IS NOT NULL AND "availability_zone" != \'\' '
        "AND (\"region\" ~ '^(${region:regex})$' OR (\"region\" IS NULL AND '${region:regex}' = '.*')) ORDER BY 1"
    )
    plain = render("acex-site", IcmpPingTelemetry(target(), PING))["templating"]["list"]
    assert [v["name"] for v in plain] == ["site"]


def should_choose_one_region_on_a_regions_dashboard():
    variables = render("acex-region", *fleet())["templating"]["list"]
    assert variables[0]["name"] == "region" and variables[0]["multi"] is False


def should_show_the_memory_of_a_node_as_a_share_when_the_node_gives_no_bytes():
    fortigate = NodePlatform(vendor=Vendor.fortinet, os=OS.fortinet_fortios)
    share = {"system.memory_utilization": BINDINGS.binding("system.memory_utilization", MetricSource.snmp, fortigate)}
    panels = by_title(render("acex-node", SnmpTelemetry(target(), "system", share)))

    assert "Memory utilization" in panels and "Memory used" not in panels
    assert panels["Memory utilization"]["fieldConfig"]["defaults"]["unit"] == "percent"
    assert {"Memory used", "Memory utilization"} <= titles(render("acex-node", *fleet()))


def should_show_counters_as_rates_and_states_by_their_names():
    panels = by_title(render("acex-interface", *fleet()))
    assert panels["Traffic"]["fieldConfig"]["defaults"]["unit"] == "bps"
    oper = panels["Oper status"]
    options = oper["fieldConfig"]["defaults"]["mappings"][0]["options"]
    assert {int(v): o["text"] for v, o in options.items()} == CATALOG.get("interface.oper_status").states


def should_show_the_worst_nodes_of_a_large_site_rather_than_a_line_each():
    small = titles(render("acex-site", *fleet()))
    assert "Latency" in small and "Worst latency" not in small
    many = [Everything(target(i, f"dc-acc-{i}", "dc")) for i in range(60)]
    large = titles(render("acex-site", *many))
    assert "Worst latency" in large and "Latency" not in large


def should_group_a_site_by_role_when_the_nodes_have_roles():
    assert "Per role" in titles(render("acex-site", *fleet()))
    assert "Per role" not in titles(render("acex-site", IcmpPingTelemetry(target(), PING)))


@pytest.mark.parametrize("uid", sorted(DASHBOARDS))
def should_lay_out_panels_without_overlap_inside_24_columns(uid):
    panels = render(uid, *fleet())["panels"]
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
    dashboard = render(uid, *fleet())
    assert json.loads(json.dumps(dashboard)) == dashboard
    assert dashboard["uid"] == uid and dashboard["editable"] is False
    assert {p["datasource"]["uid"] for p in dashboard["panels"] if p["type"] != "row"} == {"acex-influxdb-0"}
    assert {link["url"] for link in dashboard["links"]} == {f"/d/{other}" for other in DASHBOARDS if other != uid}


@pytest.mark.parametrize("uid", sorted(DASHBOARDS))
def should_leave_out_a_section_with_no_panels(uid):
    components = [IcmpPingTelemetry(target(), PING), SnmpTelemetry(target(), "system", UPTIME)]
    offered = {d["uid"] for d in renderer(*components).list_dashboards()}
    if uid not in offered:
        return
    panels = render(uid, *components)["panels"]
    for this, following in zip(panels, [*panels[1:], None], strict=True):
        if this["type"] == "row":
            assert following is not None and following["type"] != "row", this["title"]


def should_know_the_nodes_labels_and_sites_of_what_is_collected():
    collected = Collected(
        [IcmpPingTelemetry(target(1), PING), IcmpPingTelemetry(target(2, "sto-acc-01", region="EMEA"), PING)]
    )
    assert collected.nodes["reachability.latency"] == {1, 2}
    assert {"node", "site", "region", "source"} <= collected.labels
    assert collected.largest_site == 2


def should_tag_a_nodes_telemetry_with_its_role():
    assert target(role="access").tags()["role"] == "access"
    assert "role" not in target().tags()


def should_match_one_choice_as_it_is_and_several_by_a_pattern_that_all_also_matches_a_missing_tag():
    """An interface name has slashes, which a pattern would have to escape; and a tag InfluxDB has persisted can be
    matched only as it is, not through a function of it."""
    from acex.observability.renderers.grafana.dashboards.signals import Selection, Variable

    one, several = Selection([Variable("interface", "Interface", multi=False), Variable("site", "Site")]).conditions()
    assert one == "\"interface\" = '${interface}'"
    assert several == "(\"site\" ~ '^(${site:regex})$' OR (\"site\" IS NULL AND '${site:regex}' = '.*'))"


def should_give_grafana_a_datasource_that_reads_influxdb_3_with_sql():
    from acex.observability.renderers.grafana.datasources import make_datasource
    from acex.settings.influxdb import InfluxDBOutput

    datasource = make_datasource(InfluxDBOutput(url="http://influx:8181", database="acex", token="t"), 0)
    assert datasource["uid"] == "acex-influxdb-0"
    assert datasource["jsonData"] == {"version": "SQL", "dbName": "acex", "insecureGrpc": True}
    assert datasource["secureJsonData"] == {"token": "t"}
    tls = make_datasource(InfluxDBOutput(url="https://influx:8181", database="acex"), 0)
    assert tls["jsonData"]["insecureGrpc"] is False


def should_offer_no_dashboard_without_an_influxdb_3_to_read():
    """Every panel would fail: no InfluxDB is the same as nothing collected, and so is one that is not version 3."""
    assert renderer(*fleet(), influxdb=None).list_dashboards() == []
    assert renderer(*fleet(), influxdb=InfluxDBSettings()).list_dashboards() == []
    assert renderer(*fleet(), influxdb=InfluxDBSettings(url="http://influx:8086", version="v2")).list_dashboards() == []
    with pytest.raises(Exception) as refused:
        renderer(*fleet(), influxdb=None).get_dashboard("acex-global")
    assert refused.value.status_code == 404 and "InfluxDB 3" in refused.value.detail


def should_count_the_nodes_of_the_inventory_that_telemetry_reaches():
    """Coverage: the share of the inventory that is measured, and the nodes that are not, by name."""
    panels = by_title(render("acex-global", *fleet()))
    measured = panels["Measured"]["targets"][0]["rawSql"]
    assert 'FROM "inventory"' in measured and 'LEFT JOIN s ON i."node" = s."seen"' in measured
    assert 'count("seen") * 100.0 / count(*)' in measured
    blind = by_title(render("acex-site", *fleet()))["Not measured"]["targets"][0]["rawSql"]
    assert blind.endswith('WHERE "seen" IS NULL ORDER BY "node"')


def should_show_risk_and_where_things_are_heading_on_the_network_overview():
    panels = by_title(render("acex-global", *fleet()))
    assert 'FROM "cve"' in panels["Exposed to critical CVEs"]["targets"][0]["rawSql"]
    trends = [p for p in panels.values() if p.get("timeFrom")]
    assert {p["timeFrom"] for p in trends} == {"7d", "24h"}
    assert all(p["options"]["showPercentChange"] for p in trends)
    shadow = panels["Shadow changes per day (7 d)"]
    assert shadow["options"]["percentChangeColorMode"] == "inverted" and shadow["interval"] == "1d"


def should_flag_full_and_flapping_links_from_the_health_of_each_node():
    panels = by_title(render("acex-global", *fleet()))
    assert '"interfaces_hot"' in panels["Nodes with full links"]["targets"][0]["rawSql"]
    assert '"interfaces_flapping"' in panels["Nodes with flapping links"]["targets"][0]["rawSql"]
    only_ping = titles(render("acex-global", IcmpPingTelemetry(target(), PING)))
    assert not only_ping & {"Nodes with full links", "Nodes with flapping links", "Nodes with a problem (24 h)"}
