"""Where each metric comes from: the bindings, their checks, their coverage, and the source chosen per node."""

import pytest
from acex_devkit.metrics import (
    BindingCatalog,
    IcmpBinding,
    MdtBinding,
    MetricBindings,
    MetricSource,
    NodePlatform,
    PlatformMatch,
    SnmpBinding,
    SourceResolver,
)
from acex_devkit.models.platform import OS, Vendor
from pydantic import ValidationError

BINDINGS = BindingCatalog()
UPTIME = "1.3.6.1.2.1.1.3.0"
IF_X_TABLE = "1.3.6.1.2.1.31.1.1"
IN_OCTETS = f"{IF_X_TABLE}.1.6"
IF_NAME = f"{IF_X_TABLE}.1.1"
IF_TABLE = "1.3.6.1.2.1.2.2"
IF_DESCR = f"{IF_TABLE}.1.2"
DOT3_STATS_TABLE = "1.3.6.1.2.1.10.7.2"


def problems(name: str, **sources) -> str:
    with pytest.raises(ValueError) as raised:
        BindingCatalog({name: MetricBindings(**sources)})
    return str(raised.value)


# ── the shipped bindings ─────────────────────────────────────────────────────────────────────────────────────


def test_the_shipped_bindings_are_valid_and_cover_reachability_and_uptime_everywhere():
    coverage = BINDINGS.coverage()

    for vendor in Vendor:
        assert coverage["reachability.latency"][vendor] == [MetricSource.icmp]
        assert coverage["system.uptime"][vendor] == [MetricSource.snmp]
    assert "interface.in_utilization" not in coverage  # derived, never collected


def test_uptime_is_read_in_seconds_from_hundredths():
    binding = BINDINGS.binding("system.uptime", MetricSource.snmp, NodePlatform(vendor=Vendor.cisco))

    assert (binding.oid, binding.scale, binding.decimals) == (UPTIME, 0.01, 2)


def test_the_coverage_table_has_a_row_per_metric_and_a_column_per_vendor():
    header, *rows = BINDINGS.coverage_table().splitlines()

    assert header.split() == ["metric", *Vendor]
    assert rows[0].split()[0] == "reachability.latency"
    assert len(rows) == len([d for d in BINDINGS.metrics if d.bound])
    assert not any(row.startswith("health.") for row in rows)  # summed up by the agents, bound by nobody


def test_a_summed_up_metric_cannot_be_bound():
    with pytest.raises(ValueError, match="summed up by the telemetry agents"):
        BindingCatalog({"health.unreachable": MetricBindings(icmp=[IcmpBinding(field="x")])})


def test_a_file_binds_the_metrics_of_its_own_domain(tmp_path):
    (tmp_path / "system.yaml").write_text("reachability.latency:\n  icmp:\n    - field: x\n")

    with pytest.raises(ValueError, match="not of the domain system"):
        BindingCatalog.read_files([tmp_path / "system.yaml"])


# ── the most specific rule wins ──────────────────────────────────────────────────────────────────────────────


def test_the_rule_for_a_model_wins_over_os_vendor_and_every_platform():
    rules = [
        SnmpBinding(oid="1.1.0"),
        SnmpBinding(match=PlatformMatch(vendor=Vendor.cisco), oid="1.2.0"),
        SnmpBinding(match=PlatformMatch(os=OS.cisco_iosxe), oid="1.3.0"),
        SnmpBinding(match=PlatformMatch(model="C9300-48P"), oid="1.4.0"),
    ]
    catalog = BindingCatalog({"system.uptime": MetricBindings(snmp=rules)})
    platforms = [
        NodePlatform(vendor=Vendor.juniper),
        NodePlatform(vendor=Vendor.cisco, os=OS.cisco_ios),
        NodePlatform(vendor=Vendor.cisco, os=OS.cisco_iosxe),
        NodePlatform(vendor=Vendor.cisco, os=OS.cisco_iosxe, model="C9300-48P"),
    ]

    chosen = [catalog.binding("system.uptime", MetricSource.snmp, platform).oid for platform in platforms]

    assert chosen == ["1.1.0", "1.2.0", "1.3.0", "1.4.0"]
    assert catalog.binding("system.uptime", MetricSource.mdt, NodePlatform()) is None


def test_a_rule_for_a_model_or_os_counts_for_its_vendor_in_the_coverage():
    rules = [SnmpBinding(match=PlatformMatch(os=OS.juniper_junos), oid="1.1.0")]
    coverage = BindingCatalog({"system.uptime": MetricBindings(snmp=rules)}).coverage()["system.uptime"]

    assert coverage[Vendor.juniper] == [MetricSource.snmp]
    assert coverage[Vendor.cisco] == []


# ── what is refused ──────────────────────────────────────────────────────────────────────────────────────────


def test_a_binding_names_a_metric_of_the_catalog_that_is_collected():
    assert "not a metric of the catalog" in problems("system.nothing", icmp=[IcmpBinding(field="x")])
    assert "derived by the server" in problems("interface.in_utilization", snmp=[SnmpBinding(oid="1.1.0")])


def test_an_interface_metric_says_which_column_gives_the_interface():
    found = problems("interface.in_octets", snmp=[SnmpBinding(table=IF_X_TABLE, oid=IN_OCTETS)])
    assert "does not say which column or key gives 'interface'" in found

    good = SnmpBinding(table=IF_X_TABLE, oid=IN_OCTETS, labels={"interface": IF_NAME})
    assert BindingCatalog({"interface.in_octets": MetricBindings(snmp=[good])}).get("interface.in_octets")


def test_a_label_the_metric_has_not_is_refused():
    rule = SnmpBinding(table=IF_X_TABLE, oid=IN_OCTETS, labels={"interface": IF_NAME, "vlan": IF_NAME})
    assert "has no label 'vlan'" in problems("interface.in_octets", snmp=[rule])


def test_a_column_may_come_from_a_table_indexed_as_its_own():
    """ifXTable is indexed by ifIndex as ifTable is, so its columns join ifTable's rows."""
    joined = SnmpBinding(table=IF_TABLE, joined=[IF_X_TABLE], oid=IN_OCTETS, labels={"interface": IF_DESCR})
    assert joined.joined == [IF_X_TABLE]
    with pytest.raises(ValidationError, match="or of one joined to it"):
        SnmpBinding(
            table=IF_TABLE, joined=[IF_X_TABLE], oid="1.3.6.1.4.1.9.9.13.1.4.1.3", labels={"interface": IF_DESCR}
        )
    with pytest.raises(ValidationError, match="can be joined"):
        SnmpBinding(oid=UPTIME, joined=[IF_X_TABLE])


def test_every_interface_metric_is_one_row_per_interface_named_by_its_full_name():
    """The same `interface` tag on every interface metric: the dashboards and a node's health join on it, and a
    driver reads the full name (GigabitEthernet1/0/1), which is ifDescr, back to ACEX's identity of the port."""
    platform = NodePlatform(vendor=Vendor.arista)
    interface = [d.name for d in BINDINGS.metrics if d.interface and d.bound]
    rules = [BINDINGS.binding(name, MetricSource.snmp, platform) for name in interface]

    assert all(rules), "every interface metric read from devices is bound for any vendor"
    assert {(r.table, tuple(r.joined), r.labels["interface"]) for r in rules} == {
        (IF_TABLE, (IF_X_TABLE, DOT3_STATS_TABLE), IF_DESCR)
    }
    assert BINDINGS.binding("interface.in_octets", MetricSource.snmp, platform).oid == IN_OCTETS  # 64-bit


def test_cisco_cpu_memory_fans_and_power_supplies_are_read_from_its_own_mibs():
    cisco = NodePlatform(vendor=Vendor.cisco, os=OS.cisco_iosxe)
    cpu = BINDINGS.binding("system.cpu_utilization", MetricSource.snmp, cisco)
    used = BINDINGS.binding("system.memory_used", MetricSource.snmp, cisco)
    fans = BINDINGS.binding("hardware.fan_status", MetricSource.snmp, cisco)
    psus = BINDINGS.binding("hardware.psu_status", MetricSource.snmp, cisco)

    assert cpu.oid.startswith("1.3.6.1.4.1.9.9.109.") and set(cpu.labels) == {"cpu"}
    assert used.oid.startswith("1.3.6.1.4.1.9.9.48.") and set(used.labels) == {"pool"}
    assert (
        fans.states == psus.states == {1: "ok", 2: "warning", 3: "critical", 4: "failed", 5: "not_present", 6: "failed"}
    )
    assert BINDINGS.binding("hardware.fan_status", MetricSource.snmp, NodePlatform(vendor=Vendor.juniper)) is None


def test_columns_are_of_their_table_and_labels_come_from_columns():
    with pytest.raises(ValidationError, match="not a column of the table"):
        SnmpBinding(table=IF_X_TABLE, oid="1.3.6.1.2.1.2.2.1.10", labels={"interface": IF_NAME})
    with pytest.raises(ValidationError, match="names its table"):
        SnmpBinding(oid=IN_OCTETS, labels={"interface": IF_NAME})
    with pytest.raises(ValidationError):
        SnmpBinding(oid="IF-MIB::ifInOctets")  # numbers only, so telegraf needs no MIBs


def test_a_model_must_be_a_declared_device_type():
    rule = SnmpBinding(match=PlatformMatch(model="No Such Box"), oid=UPTIME)
    assert "'No Such Box' is not a declared device type" in problems("system.uptime", snmp=[rule])


def test_a_scale_is_a_power_of_ten_below_one_and_not_for_a_state():
    assert "not a power of ten below one" in problems("system.uptime", snmp=[SnmpBinding(oid=UPTIME, scale=0.5)])
    fan = SnmpBinding(table="1.2.3", oid="1.2.3.1.3", labels={"component": "1.2.3.1.2"}, scale=0.1)
    assert "a state is not scaled" in problems("hardware.fan_status", snmp=[fan])


def test_states_map_to_states_of_the_metric():
    fan = SnmpBinding(table="1.2.3", oid="1.2.3.1.3", labels={"component": "1.2.3.1.2"}, states={1: "normal"})
    assert "'normal' is not a state of hardware.fan_status" in problems("hardware.fan_status", snmp=[fan])
    assert "has states but system.uptime is a gauge" in problems(
        "system.uptime", snmp=[SnmpBinding(oid=UPTIME, states={1: "ok"})]
    )


def test_two_rules_for_the_same_platforms_are_refused():
    found = problems("system.uptime", snmp=[SnmpBinding(oid=UPTIME), SnmpBinding(oid="1.2.0")])
    assert "two rules for every platform" in found


def test_ping_has_no_labels_of_its_own():
    assert "ping has no interface" in problems("interface.in_octets", icmp=[IcmpBinding(field="x")])


# ── the source of each metric of a node ──────────────────────────────────────────────────────────────────────


def test_streamed_telemetry_is_chosen_before_polling_when_the_agent_may_use_it():
    catalog = BindingCatalog(
        {
            "system.uptime": MetricBindings(
                snmp=[SnmpBinding(oid=UPTIME)],
                mdt=[MdtBinding(match=PlatformMatch(vendor=Vendor.cisco), path="/system/state/boot-time")],
            )
        }
    )
    resolver = SourceResolver(catalog)
    cisco, juniper = NodePlatform(vendor=Vendor.cisco), NodePlatform(vendor=Vendor.juniper)
    both = [MetricSource.snmp, MetricSource.mdt]

    assert resolver.source_of("system.uptime", cisco, both) is MetricSource.mdt
    assert resolver.source_of("system.uptime", juniper, both) is MetricSource.snmp  # no MDT rule for it
    assert resolver.source_of("system.uptime", cisco, [MetricSource.snmp]) is MetricSource.snmp
    assert resolver.source_of("system.uptime", cisco, [MetricSource.icmp]) is None


def test_the_plan_of_a_node_collects_each_metric_from_one_source():
    plan = SourceResolver().plan(NodePlatform(vendor=Vendor.cisco), [MetricSource.icmp, MetricSource.snmp])

    assert set(plan[MetricSource.icmp]) == {"reachability.latency", "reachability.jitter", "reachability.packet_loss"}
    assert "system.uptime" in plan[MetricSource.snmp] and "interface.in_octets" in plan[MetricSource.snmp]
    assert "hardware.fan_status" in plan[MetricSource.snmp]  # bound for Cisco
    juniper = SourceResolver().plan(NodePlatform(vendor=Vendor.juniper), [MetricSource.snmp])[MetricSource.snmp]
    assert "interface.in_octets" in juniper and "hardware.fan_status" not in juniper
    assert SourceResolver().plan(NodePlatform(), [MetricSource.icmp]).keys() == {MetricSource.icmp}
