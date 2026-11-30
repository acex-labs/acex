from enum import Enum
from typing import Literal, Optional, Union

from acex.api.routers.config_components import (
    _build_catalog,
    _enum_values,
    _type_label,
    _unwrap_attribute_value,
)
from acex_devkit.models import AttributeValue


class Action(Enum):
    TRAP = "trap"
    SHUTDOWN = "shutdown"


# `X | None` and `Optional[X]` are different objects before Python 3.14, so these tests spell out both.
def test_optional_attribute_value_is_unwrapped_in_both_union_syntaxes():
    for annotation in (AttributeValue[int] | None, Optional[AttributeValue[int]]):  # noqa: UP045
        assert _unwrap_attribute_value(annotation) == (int, True)


def test_required_attribute_value_is_not_optional():
    assert _unwrap_attribute_value(AttributeValue[str]) == (str, False)


def test_optional_field_that_is_not_an_attribute_value_gives_no_type():
    assert _unwrap_attribute_value(int | None) == (None, True)


def test_union_of_types_gets_one_label_in_both_syntaxes():
    assert _type_label(int | str) == "string"
    assert _type_label(Union[int, str]) == "string"  # noqa: UP007


def test_enum_values_are_found_inside_a_union_in_both_syntaxes():
    choices = ["trap", "shutdown"]
    assert _enum_values(Action | None) == choices
    assert _enum_values(Optional[Action]) == choices  # noqa: UP045
    assert _enum_values(Optional[Literal["trap", "shutdown"]]) == choices  # noqa: UP045


def test_catalog_lists_the_optional_attributes_of_a_vlan():
    vlan = next(c for c in _build_catalog().components if c.name == "Vlan")
    fields = {f.name: f for f in vlan.fields}

    assert {"name", "vlan_id", "vlan_name", "network_instance"} <= set(fields)
    assert fields["name"].required
    assert not fields["vlan_id"].required
    assert fields["vlan_id"].type == "integer"


def _catalog_fields(component: str) -> dict:
    found = next(c for c in _build_catalog().components if c.name == component)
    return {f.name: f for f in found.fields}


def test_documented_values_of_a_free_text_field_are_a_hint_not_a_dropdown():
    mode = _catalog_fields("SpanningTreeGlobal")["mode"]

    assert mode.allowed_values == ["rapid-pvst", "pvst", "mst"]
    assert mode.enum_values is None  # the Builder turns enum_values into a dropdown
    assert mode.type == "string"
    assert not mode.required


def test_documented_range_of_a_number_field():
    hold_count = _catalog_fields("SpanningTreeRSTP")["hold_count"]
    assert (hold_count.min_value, hold_count.max_value) == (1, 10)
    assert hold_count.allowed_values is None

    # A required field keeps its marks and stays required.
    instance_id = _catalog_fields("SpanningTreeMstpInstance")["instance_id"]
    assert (instance_id.min_value, instance_id.max_value) == (1, 4094)
    assert instance_id.required


def test_documented_numbers_are_listed_as_text_like_the_other_values():
    hash_type = _catalog_fields("LocalUser")["password_hash_type"]
    assert hash_type.allowed_values == ["5", "7", "8", "9"]


def test_choices_of_a_list_field_are_documented_without_making_it_a_dropdown():
    algorithm = _catalog_fields("LacpConfig")["load_balance_algorithm"]

    assert algorithm.type == "list[enum]"
    assert algorithm.allowed_values
    assert algorithm.enum_values is None


def test_a_union_with_a_literal_is_not_turned_into_a_choice():
    source = _catalog_fields("Ipv4AclEntry")["source_address"]

    assert source.enum_values is None
    assert source.allowed_values is None


def test_a_marked_field_still_takes_what_the_drivers_accept():
    from acex_devkit.models.spanning_tree import MstpAttributes, SpanningTreeGlobalAttributes

    for loose in ("RAPID_PVST", "mstp", "rstp"):
        assert SpanningTreeGlobalAttributes(mode=loose).mode.value == loose
    assert MstpAttributes(max_hop=999).max_hop.value == 999
