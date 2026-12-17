from acex.configuration.components.base_component import ConfigComponent
from acex_devkit.models.reference import ReferenceTo
from acex_devkit.models.routing_policy import (
    PrefixListAttributes,
    PrefixListEntryAttributes,
    RoutePolicyAttributes,
    RoutePolicyStatementAttributes,
)


def named_by_sequence(kwargs: dict) -> None:
    if "name" not in kwargs and "sequence" in kwargs:
        kwargs["name"] = str(kwargs["sequence"])


def name_of(parent) -> str:
    return parent if isinstance(parent, str) else parent.name


class PrefixList(ConfigComponent):
    """
    A named list of prefixes that a route policy matches routes against
    """

    type = "prefix_list"
    model_cls = PrefixListAttributes


class PrefixListEntry(ConfigComponent):
    """
    One entry of a prefix list. Without a name, it is named by its sequence number.
    """

    type = "prefix_list_entry"
    model_cls = PrefixListEntryAttributes

    def pre_init(self):
        named_by_sequence(self.kwargs)
        if "prefix_list" in self.kwargs:
            self.kwargs["prefix_list"] = name_of(self.kwargs["prefix_list"])


class RoutePolicy(ConfigComponent):
    """
    A named set of statements that accept or reject routes and change the attributes of the ones accepted
    """

    type = "route_policy"
    model_cls = RoutePolicyAttributes


class RoutePolicyStatement(ConfigComponent):
    """
    One statement of a route policy: what a route must match, and what is done to it. Without a name, it is named by
    its sequence number.
    """

    type = "route_policy_statement"
    model_cls = RoutePolicyStatementAttributes
    references = {"match_prefix_list": PrefixList}

    def pre_init(self):
        named_by_sequence(self.kwargs)
        if "policy" in self.kwargs:
            self.kwargs["policy"] = name_of(self.kwargs["policy"])
        interface = self.kwargs.get("match_interface")
        if interface is not None:
            self.kwargs["match_interface"] = ReferenceTo(pointer=f"interfaces.{name_of(interface)}")
