"""A patch as iBOS takes it. The mapper's patch writes the desired lines of what differs; iBOS needs more than that
in places:

- VLAN membership and addresses are added to, not overwritten: what a port is a member of and shouldn't be is
  removed, and so is the address a new one replaces, after the new one is there.
- `no <line>` removes only what is listed here; the rest is reported as unrendered.
- Changes are live at once, so nothing is written that takes the address of a management connection of the node
  away, shuts down the interface holding it or changes that interface's VLANs, and no default route is removed."""

import ipaddress
import logging
import re
from typing import Any

from acex_devkit.configdiffer import ComponentChange, Diff
from acex_devkit.drivers.mapper import Block, Mapper
from acex_devkit.drivers.mapper.patch import Patch, Rendered
from acex_devkit.drivers.mapper.syntax import Item, Tree
from acex_devkit.drivers.mapper.tokens import Vlans
from acex_devkit.models.codec_result import RenderMetadata, RenderResult
from acex_devkit.models.composed_configuration import (
    ClockConfig,
    DnsServerAttributes,
    L3IpvlanInterface,
    NtpServer,
    StaticRouteNextHop,
)
from acex_devkit.models.logging import RemoteServer

from acex_driver_waystream_ibos.framing import membership

log = logging.getLogger(__name__)

VLAN_FIELDS = ("switchport_mode", "access_vlan", "trunk_allowed_vlans", "native_vlan")

# What removes a component that is one line, given that line.
REMOVALS = {
    NtpServer: (r"ntp server \S+", r"no \g<0>"),
    RemoteServer: (r"logging server \S+", r"no \g<0>"),
    DnsServerAttributes: (r"ip name-server \S+", r"no \g<0>"),
    StaticRouteNextHop: (r"(ip route (?!0\.0\.0\.0/0 )\S+ \S+)(?: \d+)?", r"no \1"),
    ClockConfig: (r"clock timezone .*", "no clock timezone"),
    # Only a VLAN's interface can be removed; a port is always there.
    L3IpvlanInterface: (r"interface (vlan\d+)", r"no interface \1"),
}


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
        return RenderResult(payload="\n".join(self.joined()), metadata=RenderMetadata(unrendered=self.unrendered))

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
            spanned = [self.desired.spans.get((*change.path, name)) for name in names]
            own = [i for i in own if any(span and span[0] <= i <= span[1] for span in spanned)]
        lines = [
            self.desired.lines[i]
            for i in own
            if not self.desired.lines[i].startswith(" switchport ") and self.desired.lines[i] not in held
        ]
        vlans = []
        if not names or names & set(VLAN_FIELDS):
            vlans = self.vlan_commands(current, self.diff.desired.interfaces.get(change.path[1]))
        if self.holds_management(current) and self.cuts(current, change.after, lines, vlans):
            log.warning(f"{'.'.join(change.path)}: not patched, it holds a management connection of the node")
            self.unrendered.append(change.path)
            return
        lines += self.replaced_address(current, lines)
        # A new VLAN interface or loopback exists once its section is entered.
        if lines or vlans or current is None:
            self.blocks.append(([header], [*lines, *vlans]))
        elif names:
            self.unrendered.append(change.path)

    def cuts(self, current: Any, after: Any, lines: list[str], vlans: list[str]) -> bool:
        address = plain(getattr(after, "ipv4", None))
        moved = address and str(address) != str(plain(getattr(current, "ipv4", None)))
        return bool(vlans) or " shutdown" in lines or bool(moved)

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

    def remove(self, change: ComponentChange, wanted: list[str]) -> None:
        start, end = self.observed.span(change.path)
        lines = [self.observed.lines[i] for i in range(start, end + 1)]
        negations = []
        if rule := REMOVALS.get(change.component_type):
            pattern, replacement = rule
            negations = [match.expand(replacement) for line in lines if (match := re.fullmatch(pattern, line))]
        if not negations or self.holds_management(self.diff.observed.interfaces.get(change.path[-1])):
            self.unrendered.append(change.path)
            return
        # What is written anyway must not be removed: the same route can be keyed differently in the two trees.
        if kept := [n for n in negations if not any(w == n[3:] or w.startswith(f"{n[3:]} ") for w in wanted)]:
            self.blocks.append(([], kept))
