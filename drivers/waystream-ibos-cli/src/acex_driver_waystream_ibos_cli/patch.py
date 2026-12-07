"""A patch as iBOS takes it. The mapper's patch writes the desired lines of what differs; iBOS needs more than that
in places:

- VLAN membership and addresses are added to, not overwritten: what a port is a member of and shouldn't be is
  removed, and so is the address a new one replaces, after the new one is there.
- `no <line>` removes only what is listed here; the rest is reported as unrendered. A whole access list is never
  removed: the diff doesn't say whether a management service is restricted by it. Nor is an aggregator that
  still has member ports.
- Joining an aggregator takes the port's VLANs away first, and taking BPDU guard away takes the edge port with
  it, which is then written again.
- A line holding a masked secret is never written.
- Changes are live at once, so nothing is written that takes the address of a management connection of the node
  away, shuts down the interface holding it or changes its speed, VLANs or aggregator, and no default route is
  removed."""

import ipaddress
import logging
import re
from typing import Any

from acex_devkit.configdiffer import ComponentChange, Diff
from acex_devkit.drivers.mapper import Block, Mapper
from acex_devkit.drivers.mapper.patch import Patch, Rendered
from acex_devkit.drivers.mapper.syntax import Item, Tree
from acex_devkit.drivers.mapper.tokens import Vlans
from acex_devkit.models.acl_model import Ipv4AclEntryAttributes
from acex_devkit.models.codec_result import RenderMetadata, RenderResult
from acex_devkit.models.composed_configuration import (
    ClockConfig,
    DnsServerAttributes,
    Ieee8023adLagInterface,
    L3IpvlanInterface,
    NtpServer,
    SnmpCommunity,
    SnmpServer,
    StaticRouteNextHop,
)
from acex_devkit.models.logging import RemoteServer
from acex_devkit.models.spanning_tree import MstpAttributes, MstpInstanceAttributes
from acex_devkit.normalizer import MASK

from acex_driver_waystream_ibos_cli.framing import MST_SETTINGS, membership

log = logging.getLogger(__name__)

VLAN_FIELDS = ("switchport_mode", "access_vlan", "trunk_allowed_vlans", "native_vlan")
# Fields written on one line, which is spanned under the first of them.
ONE_LINE = ({"lacp_mode", "aggregate_id"}, {"speed", "duplex"})
# On the port ACEX comes in by, any of these could take the session with it.
CUTTING = (" shutdown", " port aggregator join ", " media ")

# What removes a component, given each of its lines: the pattern a line has and what takes it away.
REMOVALS = {
    NtpServer: ((r"ntp server \S+", r"no \g<0>"),),
    RemoteServer: ((r"logging server \S+", r"no \g<0>"),),
    DnsServerAttributes: ((r"ip name-server \S+", r"no \g<0>"),),
    StaticRouteNextHop: ((r"(ip route (?!0\.0\.0\.0/0 )\S+ \S+)(?: \d+)?", r"no \1"),),
    ClockConfig: ((r"clock timezone .*", "no clock timezone"),),
    SnmpCommunity: ((rf"snmp-community (?!{re.escape(MASK)})(\S+)", r"no snmp-community \1"),),
    SnmpServer: ((r"snmp-notify (\S+) .*", r"no snmp-notify \1"),),
    Ipv4AclEntryAttributes: ((r" seq (\d+) .*", r" no seq \1"),),
    MstpAttributes: ((rf"mst ({MST_SETTINGS}) \d+", r"no mst \1"),),
    MstpInstanceAttributes: (
        (r"mst instance \d+ vlan \S+", r"no \g<0>"),
        (r"(mst instance \d+ priority) \d+", r"no \1"),
    ),
    # Only a VLAN's interface and an aggregator can be removed; a port is always there.
    L3IpvlanInterface: ((r"interface (vlan\d+)", r"no interface \1"),),
    Ieee8023adLagInterface: ((r"interface (aggregator\d+)", r"no interface \1"),),
}
BPDU_GUARD_OFF = " no spanning-tree edgeport bpdu-guard enable"


def plain(value: Any) -> Any:
    return Tree.unwrap(value) if value is not None else None


def vlans_of(component: Any) -> tuple:
    return membership(*(plain(getattr(component, name, None)) for name in VLAN_FIELDS))


class WaystreamIBOSPatch(Patch):
    def __init__(self, mapper: Mapper, diff: Diff, context: Any, management: set[str]):
        super().__init__(mapper, diff, context)
        self.observed = Rendered(mapper, diff.observed, context)
        self.desired = Rendered(mapper, diff.desired, context)
        self.management = management
        self.syntax = self.blocks_by_type(mapper.blocks)

    @classmethod
    def blocks_by_type(cls, blocks: tuple) -> dict[type, Block]:
        found: dict[type, Block] = {}
        for block in blocks:
            found |= {component: block for component in block.types}
            found |= cls.blocks_by_type(tuple(entry for entry in block.body if isinstance(entry, Block)))
        return found

    def render(self) -> RenderResult[str]:
        written = self.diff.added + self.diff.changed
        wanted = [self.desired.lines[i] for c in written if self.desired.has(c.path) for i in self.lines_of(c.path)]
        removed = self.expressed(self.diff.removed, self.observed)
        for change in sorted(removed, key=lambda c: self.observed.span(c.path)):
            self.remove(change, wanted)
        expressed = self.expressed(written, self.desired)
        for change in sorted(expressed, key=lambda c: self.desired.span(c.path)):
            self.write(change)
        payload = "\n".join(line for line in self.joined() if MASK not in line)
        return RenderResult(payload=payload, metadata=RenderMetadata(unrendered=self.unrendered))

    def lines_of(self, path: list[str]) -> range:
        start, end = self.desired.span(path)
        return range(start, end + 1)

    # Writing

    def fields(self, component_type: type) -> set[str]:
        """The component's fields its syntax has lines for."""
        block = self.syntax.get(component_type)
        if block is None:
            return set()
        entries = block.entries[component_type]
        found = {name for entry in entries if isinstance(entry, Item) for name in entry.fields}
        return found | set(block.header.fields if block.header is not None else ())

    def current(self, path: list[str]) -> tuple[Any, list[str]]:
        """The interface the switch holds under the name the change is written to, and its lines. Declared with
        another identity than the switch's (a port without `module_index`) the change is an add, with no `before`."""
        name = self.desired.lines[self.desired.span(path)[0]].removeprefix("interface ")
        if not self.observed.has(["interfaces", name]):
            return None, []
        start, end = self.observed.span(["interfaces", name])
        return self.diff.observed.interfaces.get(name), self.observed.lines[start : end + 1]

    def holds_management(self, component: Any) -> bool:
        address = plain(getattr(component, "ipv4", None))
        return bool(address) and str(ipaddress.IPv4Interface(address).ip) in self.management

    def write(self, change: ComponentChange) -> None:
        names = {attribute.attribute_name for attribute in change.changed_attributes}
        if names and not names & self.fields(change.component_type):
            self.unrendered.append(change.path)
        elif change.path[0] == "interfaces":
            self.write_interface(change, names)
        else:
            start, end = self.desired.span(change.path)
            context = self.desired.context(start, end)
            own = self.desired.own(change.path, start, end)
            headed = self.desired.headed(start, end)
            inside = [*context, self.desired.lines[start]] if headed else context
            lines = [self.desired.lines[i] for i in own]
            # A user's password and privilege are lines of their own.
            if "privilege" in names and len(names) == 1:
                lines = [line for line in lines if " privilege " in line]
            elif names and "privilege" not in names and len(lines) > 1:
                lines = [line for line in lines if " privilege " not in line]
            # A line the switch already holds is not sent again. The diff reports a static route as new when it is
            # declared under another name than its prefix, and the default route is what ACEX comes in by.
            if not inside and lines and all(line in self.observed.lines for line in lines):
                return
            if not inside:
                lines = [line for line in lines if line not in self.observed.lines]
            if change.component_type is MstpInstanceAttributes and change.before is not None:
                lines = [*self.dropped_vlans(change), *lines]
            if lines or headed:
                self.blocks.append((inside, lines))
            else:
                self.unrendered.append(change.path)

    def write_interface(self, change: ComponentChange, names: set[str]) -> None:
        start, end = self.desired.span(change.path)
        header = self.desired.lines[start]
        current, held = self.current(change.path)
        own = self.desired.own(change.path, start, end)
        if names:
            wanted = names.union(*(fields for fields in ONE_LINE if fields & names))
            spanned = [self.desired.spans.get((*change.path, name)) for name in wanted]
            own = [i for i in own if any(span and span[0] <= i <= span[1] for span in spanned)]
        lines = [
            self.desired.lines[i]
            for i in own
            if not self.desired.lines[i].startswith(" switchport ") and self.desired.lines[i] not in held
        ]
        vlans = []
        if not names or names & set(VLAN_FIELDS):
            vlans = self.vlan_commands(current, self.diff.desired.interfaces.get(change.path[1]))
        leaving = self.leaving(current, lines)
        if BPDU_GUARD_OFF in lines:
            lines = self.keep_edge_port(current, change.after, lines)
        if self.holds_management(current) and self.cuts(current, change.after, lines, [*vlans, *leaving]):
            log.warning(f"{'.'.join(change.path)}: not patched, it holds a management connection of the node")
            self.unrendered.append(change.path)
            return
        lines = [*leaving, *lines, *self.replaced_address(current, lines)]
        # A new VLAN interface or loopback exists once its section is entered.
        if lines or vlans or current is None:
            self.blocks.append(([header], [*lines, *vlans]))
        elif names:
            self.unrendered.append(change.path)

    @staticmethod
    def leaving(current: Any, lines: list[str]) -> list[str]:
        """What a port gives up before it joins an aggregator: another aggregator, and its VLANs."""
        if not any(line.startswith(" port aggregator join ") for line in lines):
            return []
        commands = []
        if (old := plain(getattr(current, "aggregate_id", None))) is not None:
            commands.append(f" no port aggregator join aggregator{old}")
        members, untagged = vlans_of(current)
        if untagged is not None:
            commands.append(f" no vlan untagged {untagged}")
        if members:
            commands.append(f" no vlan member {Vlans().render(members)}")
        return commands

    @staticmethod
    def keep_edge_port(current: Any, after: Any, lines: list[str]) -> list[str]:
        wanted = plain(getattr(after, "stp_portfast", None))
        if wanted is None:
            wanted = plain(getattr(current, "stp_portfast", None))
        edge = " spanning-tree edgeport"
        lines = [line for line in lines if line != edge]
        if wanted:
            lines.insert(lines.index(BPDU_GUARD_OFF) + 1, edge)
        return lines

    def dropped_vlans(self, change: ComponentChange) -> list[str]:
        """VLANs are added to an instance, so the ones it shouldn't have are taken out of it."""
        old = set(plain(change.before.vlan) or [])
        new = plain(change.after.vlan)
        gone = sorted(old - set(new)) if new is not None else []
        instance = plain(change.after.instance_id)
        return [f"no mst instance {instance} vlan {Vlans().render(gone)}"] if gone else []

    def cuts(self, current: Any, after: Any, lines: list[str], vlans: list[str]) -> bool:
        address = plain(getattr(after, "ipv4", None))
        moved = address and str(address) != str(plain(getattr(current, "ipv4", None)))
        return bool(vlans) or any(line.startswith(CUTTING) for line in lines) or bool(moved)

    @staticmethod
    def replaced_address(current: Any, lines: list[str]) -> list[str]:
        """What removes the address a new one replaces. It goes by address and mask."""
        old = plain(getattr(current, "ipv4", None))
        written = next((line for line in lines if line.startswith(" ip address ")), None)
        if not old or written is None:
            return []
        old = ipaddress.IPv4Interface(old)
        removed = f" ip address {old.ip} {old.netmask}"
        return [] if removed == written else [f" no{removed}"]

    @staticmethod
    def vlan_commands(current: Any, desired: Any) -> list[str]:
        members, untagged = vlans_of(desired)
        if members is None:
            return []
        old_members, old_untagged = vlans_of(current) if current is not None else (None, None)
        old = set(old_members or [])
        commands = []
        if old_untagged is not None and old_untagged != untagged:
            commands.append(f" no vlan untagged {old_untagged}")
        if gone := sorted(old - set(members)):
            commands.append(f" no vlan member {Vlans().render(gone)}")
        if added := sorted(set(members) - old):
            commands.append(f" vlan member {Vlans().render(added)}")
        if untagged is not None and untagged != old_untagged:
            commands.append(f" vlan untagged {untagged}")
        return commands

    # Removing

    def has_members(self, component: Any) -> bool:
        aggregate = plain(getattr(component, "aggregate_id", None))
        return any(
            interface.type != "ieee8023adLag" and plain(getattr(interface, "aggregate_id", None)) == aggregate
            for interface in self.diff.observed.interfaces.values()
        )

    def remove(self, change: ComponentChange, wanted: list[str]) -> None:
        start, end = self.observed.span(change.path)
        lines = [self.observed.lines[i] for i in range(start, end + 1)]
        negations = [
            match.expand(replacement)
            for line in lines
            for pattern, replacement in REMOVALS.get(change.component_type, ())
            if (match := re.fullmatch(pattern, line))
        ]
        context = []
        if change.component_type is Ipv4AclEntryAttributes:
            context = self.observed.context(start, end)
            # An entry of an access list that is not declared stays, like the list.
            if not self.desired.has(change.path[:3]):
                negations = []
        interface = self.diff.observed.interfaces.get(change.path[-1])
        stays = change.component_type is Ieee8023adLagInterface and self.has_members(interface)
        if not negations or stays or self.holds_management(interface):
            self.unrendered.append(change.path)
            return
        # What is written anyway must not be removed: the same route can be keyed differently in the two trees.
        written = [w.strip() for w in wanted]
        kept = [n for n in negations if context or not any(w == n[3:] or w.startswith(f"{n[3:]} ") for w in written)]
        if kept:
            self.blocks.append((context, kept))
