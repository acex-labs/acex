"""Prefix lists and route maps on a FortiGate: read from `show full-configuration`, written and patched. Names and
addresses are made up."""

import pytest
from acex.configuration.components.interfaces.interfaces import Loopback
from acex.configuration.components.routing_policy import PrefixList, PrefixListEntry, RoutePolicy, RoutePolicyStatement
from acex.configuration.configuration import Configuration
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.models.composed_configuration import ComposedConfiguration
from acex_driver_fortinet_fortios_cli.codec import FortinetFortiOSCodec

DEVICE = """\
config system interface
    edit "loopback0"
        set vdom "root"
        set vrf 0
        set ip 198.18.255.1 255.255.255.255
        set type loopback
    next
end
config router prefix-list
    edit "CUSTOMERS"
        set comments "Customer prefixes"
        config rule
            edit 10
                set action permit
                set prefix 198.18.0.0 255.255.0.0
                set ge 20
                set le 24
            next
            edit 20
                set action deny
                set prefix 0.0.0.0 0.0.0.0
                unset ge
                unset le
            next
        end
    next
    edit "EMPTY"
    next
end
config router route-map
    edit "TO-CORE"
        set comments "To the core"
        config rule
            edit 10
                set action permit
                set match-as-path ''
                set match-community ''
                set match-origin none
                set match-interface "loopback0"
                set match-ip-address "CUSTOMERS"
                set match-ip6-address ''
                unset match-metric
                unset match-tag
                unset match-vrf
                set set-aspath-action prepend
                set set-ip-nexthop 192.0.2.1
                unset set-ip6-nexthop
                set set-local-preference 200
                set set-metric 50
                set set-origin none
                set set-tag 7
                set set-weight 100
            next
            edit 20
                set action deny
                set match-interface ''
                set match-ip-address ''
                set match-metric 9
                set match-tag 5
                unset set-ip6-nexthop
            next
        end
    next
end
config system global
    set hostname "FGT-1"
end
"""

EMPTY = """\
config router prefix-list
end
config router route-map
end
config system global
    set hostname "FGT-1"
end
"""


def composed(*components) -> ComposedConfiguration:
    """What the backend hands a driver: composed from components, and through JSON, as it is kept."""
    configuration = Configuration("lab")
    for component in components:
        configuration.add(component)
    model = configuration.as_model()
    return type(model).model_validate_json(model.model_dump_json())


def declared(
    seq10_preference: int = 200, with_20: bool = True, entry_20: bool = True, prefix_list: str = "CUSTOMERS"
) -> ComposedConfiguration:
    """What DEVICE holds, with the edits a test asks for."""
    loopback = Loopback(name="loopback0", index=0, ipv4="198.18.255.1/32")
    customers = PrefixList(name="CUSTOMERS", description="Customer prefixes")
    parts = [
        loopback,
        customers,
        PrefixListEntry(prefix_list=customers, sequence=10, action="permit", prefix="198.18.0.0/16", ge=20, le=24),
    ]
    if entry_20:
        parts.append(PrefixListEntry(prefix_list=customers, sequence=20, action="deny", prefix="0.0.0.0/0"))
    parts.append(PrefixList(name="EMPTY"))
    if prefix_list != "CUSTOMERS":
        other = PrefixList(name=prefix_list)
        parts.append(other)
    else:
        other = customers
    policy = RoutePolicy(name="TO-CORE", description="To the core")
    parts += [
        policy,
        RoutePolicyStatement(
            policy=policy,
            sequence=10,
            action="permit",
            match_prefix_list=other,
            match_interface=loopback,
            set_next_hop="192.0.2.1",
            set_local_preference=seq10_preference,
            set_metric=50,
            set_tag=7,
            set_weight=100,
        ),
    ]
    if with_20:
        parts.append(RoutePolicyStatement(policy=policy, sequence=20, action="deny", match_tag=5, match_metric=9))
    return composed(*parts)


def read(text: str):
    return FortinetFortiOSCodec().parse(text, None)


def patch(desired: ComposedConfiguration, observed: str = EMPTY, prune: bool = False):
    """The patch for the route policy of the device: what the rest of it holds is not in the scope."""
    codec = FortinetFortiOSCodec()
    diff = ConfigDiffer().diff(desired_config=desired, observed_config=read(observed).configuration)
    return codec.render_patch(diff.scoped(["routing_policy", "interfaces"], prune), None)


def test_a_prefix_list_is_read_with_its_entries():
    lists = read(DEVICE).configuration.routing_policy.prefix_lists

    customers = lists["CUSTOMERS"]
    assert customers.description.value == "Customer prefixes"
    first = customers.entries["10"]
    assert (first.sequence.value, first.action.value, first.prefix.value) == (10, "permit", "198.18.0.0/16")
    assert (first.ge.value, first.le.value) == (20, 24)
    second = customers.entries["20"]
    assert second.prefix.value == "0.0.0.0/0"
    assert second.ge is None and second.le is None
    assert lists["EMPTY"].entries == {}


def test_a_route_map_is_read_with_its_statements():
    policy = read(DEVICE).configuration.routing_policy.policies["TO-CORE"]

    assert policy.description.value == "To the core"
    first = policy.statements["10"]
    assert first.action.value == "permit"
    assert first.match_prefix_list.pointer == "routing_policy.prefix_lists.CUSTOMERS"
    assert first.match_interface.pointer == "interfaces.loopback0"
    assert first.set_next_hop.value == "192.0.2.1"
    assert [first.set_local_preference.value, first.set_metric.value, first.set_tag.value, first.set_weight.value] == [
        200,
        50,
        7,
        100,
    ]
    second = policy.statements["20"]
    assert second.match_prefix_list is None and second.match_interface is None
    assert (second.match_tag.value, second.match_metric.value) == (5, 9)


def test_what_the_syntax_has_no_line_for_is_left_unmatched():
    unmatched = {entry.line.strip() for entry in read(DEVICE).metadata.unmatched}

    assert "set match-as-path ''" in unmatched
    assert "set set-aspath-action prepend" in unmatched
    assert "unset ge" in unmatched
    assert "set set-local-preference 200" not in unmatched
    assert "set prefix 198.18.0.0 255.255.0.0" not in unmatched


def test_what_is_written_reads_back_the_same():
    desired = declared()
    result = FortinetFortiOSCodec().render(desired, None)

    diff = ConfigDiffer().diff(desired_config=desired, observed_config=read(result.payload).configuration)

    assert [c.path for c in diff.get_all_changes() if c.path[0] == "routing_policy"] == []


def test_prefix_lists_are_written_before_the_route_maps_that_name_them():
    payload = FortinetFortiOSCodec().render(declared(), None).payload

    assert payload.index("config system interface") < payload.index("config router prefix-list")
    assert payload.index("config router prefix-list") < payload.index("config router route-map")
    assert 'set match-ip-address "CUSTOMERS"' in payload
    assert 'set match-interface "loopback0"' in payload
    assert "set prefix 198.18.0.0 255.255.0.0" in payload


def test_a_device_that_matches_gets_an_empty_patch():
    result = patch(declared(), DEVICE)

    assert result.payload == ""
    assert result.metadata.unrendered == []


def test_everything_is_sent_to_a_device_with_none():
    result = patch(declared(with_20=False, entry_20=False))

    assert result.payload == "\n".join(
        [
            "config system interface",
            '    edit "loopback0"',
            "        set type loopback",
            '        set vdom "root"',
            "        set ip 198.18.255.1 255.255.255.255",
            "    next",
            "end",
            "config router prefix-list",
            '    edit "CUSTOMERS"',
            '        set comments "Customer prefixes"',
            "        config rule",
            "            edit 10",
            "                set action permit",
            "                set prefix 198.18.0.0 255.255.0.0",
            "                set ge 20",
            "                set le 24",
            "            next",
            "        end",
            "    next",
            '    edit "EMPTY"',
            "    next",
            "end",
            "config router route-map",
            '    edit "TO-CORE"',
            '        set comments "To the core"',
            "        config rule",
            "            edit 10",
            "                set action permit",
            '                set match-interface "loopback0"',
            '                set match-ip-address "CUSTOMERS"',
            "                set set-ip-nexthop 192.0.2.1",
            "                set set-local-preference 200",
            "                set set-metric 50",
            "                set set-tag 7",
            "                set set-weight 100",
            "            next",
            "        end",
            "    next",
            "end",
        ]
    )
    assert result.metadata.unrendered == []


def test_a_list_with_nothing_else_is_opened_and_left_empty():
    result = patch(composed(PrefixList(name="EMPTY")))

    assert result.payload == 'config router prefix-list\n    edit "EMPTY"\n    next\nend'
    assert result.metadata.unrendered == []


def test_a_changed_value_sends_only_its_line():
    result = patch(declared(seq10_preference=300), DEVICE)

    assert result.payload == "\n".join(
        [
            "config router route-map",
            '    edit "TO-CORE"',
            "        config rule",
            "            edit 10",
            "                set set-local-preference 300",
            "            next",
            "        end",
            "    next",
            "end",
        ]
    )
    assert result.metadata.unrendered == []


def test_a_statement_that_names_another_list_sends_only_that_line():
    result = patch(declared(prefix_list="OTHER"), DEVICE)

    assert result.payload == "\n".join(
        [
            "config router prefix-list",
            '    edit "OTHER"',
            "    next",
            "end",
            "config router route-map",
            '    edit "TO-CORE"',
            "        config rule",
            "            edit 10",
            '                set match-ip-address "OTHER"',
            "            next",
            "        end",
            "    next",
            "end",
        ]
    )
    assert result.metadata.unrendered == []


def test_nothing_is_removed_without_prune():
    result = patch(declared(with_20=False, entry_20=False), DEVICE)

    assert result.payload == ""
    assert result.metadata.unrendered == []


def test_an_entry_and_a_statement_that_are_not_declared_are_deleted_by_their_number_with_prune():
    result = patch(declared(with_20=False, entry_20=False), DEVICE, prune=True)

    assert result.payload == "\n".join(
        [
            "config router route-map",
            '    edit "TO-CORE"',
            "        config rule",
            "            delete 20",
            "        end",
            "    next",
            "end",
            "config router prefix-list",
            '    edit "CUSTOMERS"',
            "        config rule",
            "            delete 20",
            "        end",
            "    next",
            "end",
        ]
    )
    assert result.metadata.unrendered == []


def test_route_maps_are_deleted_before_the_prefix_lists_they_name_with_prune():
    result = patch(ComposedConfiguration(), DEVICE, prune=True)

    assert result.payload == "\n".join(
        [
            "config router route-map",
            '    delete "TO-CORE"',
            "end",
            "config router prefix-list",
            '    delete "CUSTOMERS"',
            '    delete "EMPTY"',
            "end",
        ]
    )


def test_what_is_left_is_not_deleted_again_with_its_parent():
    result = patch(ComposedConfiguration(), DEVICE, prune=True)

    assert "delete 10" not in result.payload and "delete 20" not in result.payload
    assert [path for path in result.metadata.unrendered if path[0] == "routing_policy"] == []


@pytest.mark.parametrize("name, expected", [('A"B', 'edit "A\\"B"'), ("PLAIN", 'edit "PLAIN"')])
def test_a_name_is_quoted(name, expected):
    result = patch(composed(PrefixList(name=name, description="d")))

    assert expected in result.payload


def test_entries_are_named_by_their_number_unless_given_a_name():
    customers = PrefixList(name="CUSTOMERS")

    assert PrefixListEntry(prefix_list=customers, sequence=10).name == "10"
    assert PrefixListEntry(prefix_list=customers, sequence=10, name="first").name == "first"
    assert RoutePolicyStatement(policy=RoutePolicy(name="RM"), sequence=5).name == "5"


def test_a_statement_is_placed_in_its_route_map_and_names_what_it_matches():
    loopback = Loopback(name="loopback0", index=0, ipv4="198.18.255.1/32")
    customers = PrefixList(name="CUSTOMERS")
    policy = RoutePolicy(name="RM")
    statement = RoutePolicyStatement(
        policy=policy, sequence=10, action="permit", match_prefix_list=customers, match_interface="loopback0"
    )

    placed = composed(loopback, customers, policy, statement).routing_policy.policies["RM"].statements["10"]

    assert placed.policy.value == "RM"
    assert placed.match_prefix_list.pointer == "routing_policy.prefix_lists.CUSTOMERS"
    assert placed.match_interface.pointer == "interfaces.loopback0"
