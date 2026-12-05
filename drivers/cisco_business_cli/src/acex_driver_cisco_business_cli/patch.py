"""A patch as the switch takes it. The mapper's patch writes the desired lines of what differs; Cisco Business needs
more than that in places:

- Some settings are added to rather than overwritten (`ip default-gateway`, `ip address`), or refused while the old
  one is there (`channel-group`, an ACL entry's priority), so the old one is removed first or afterwards.
- `no <line>` is not how most things are removed, and some things must not be removed at all. Only what is known is
  removed; the rest is reported as unrendered.
- Nothing removes the address a management connection of the node points at."""

import ipaddress
import logging
import re
from collections import defaultdict
from typing import Any

from acex_devkit.configdiffer import ComponentChange, Diff
from acex_devkit.drivers.mapper import Block, Mapper
from acex_devkit.drivers.mapper.patch import Patch, Rendered
from acex_devkit.drivers.mapper.syntax import Item, Tree
from acex_devkit.models.acl_model import Ipv4AclAttributes, Ipv4AclEntryAttributes
from acex_devkit.models.codec_result import RenderMetadata, RenderResult
from acex_devkit.models.composed_configuration import (
    ClockConfig,
    DHCPSnoopingAttributes,
    DnsServerAttributes,
    NtpServer,
    SnmpCommunity,
    SnmpServer,
    StaticRouteNextHop,
    SystemConfig,
    Vlan,
)
from acex_devkit.models.logging import RemoteServer
from acex_devkit.models.spanning_tree import RstpAttributes
from acex_devkit.normalizer import MASK

log = logging.getLogger(__name__)

PRIORITY = re.compile(r" ace-priority \d+")
TRUST = "ip dhcp snooping trust"


def plain(value: Any) -> Any:
    return Tree.unwrap(value) if value is not None else None


# What removes a component that is one line, given that line.
REMOVALS = {
    Vlan: (r"vlan (\d+)", r"no vlan \1"),
    StaticRouteNextHop: (r"(ip route .*?)(?: metric \d+)?", r"no \1"),
    NtpServer: (r"(sntp server \S+)", r"no \1"),
    RemoteServer: (r"(logging host \S+).*", r"no \1"),
    DnsServerAttributes: (r"(ip name-server \S+)", r"no \1"),
    SnmpServer: (r"(snmp-server host \S+ traps) .*", r"no \1"),
    SnmpCommunity: (rf"(snmp-server community (?!{re.escape(MASK)})\S+) .*", r"no \1"),
    ClockConfig: (r"clock timezone .*", "no clock timezone"),
    RstpAttributes: (r"spanning-tree priority .*", "no spanning-tree priority"),
}


class CiscoBusinessPatch(Patch):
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
        written = [c for c in self.diff.added + self.diff.changed if self.writable(c)]
        removed = self.expressed(self.diff.removed, self.observed)
        self.clear_acl_entries(written, removed)
        # What is written anyway must not be removed: the same route can be keyed differently in the two trees and
        # so be both added and removed.
        wanted = [self.desired.lines[i].strip() for c in written if self.desired.has(c.path) for i in self.lines_of(c)]
        others = [c for c in removed if c.component_type is not Ipv4AclEntryAttributes]
        for change in sorted(others, key=lambda c: self.observed.spans.get(tuple(c.path), (0, 0))):
            self.remove(change, removed, wanted)
        for change in sorted(written, key=lambda c: self.desired.spans.get(tuple(c.path), (0, 0))):
            self.write(change)
        return RenderResult(payload="\n".join(self.joined()), metadata=RenderMetadata(unrendered=self.unrendered))

    def lines_of(self, change: ComponentChange) -> range:
        start, end = self.desired.span(change.path)
        return range(start, end + 1)

    # Writing

    def fields(self, change: ComponentChange) -> dict[str, str]:
        """The component's fields its syntax has lines for, each with the name its line is spanned by: a line
        with several fields is spanned by the first."""
        block = self.syntax.get(change.component_type)
        if block is None:
            return {}
        entries = block.entries[change.component_type]
        found = {name: entry.fields[0] for entry in entries if isinstance(entry, Item) for name in entry.fields}
        if block.header is not None:
            found |= {name: block.header.fields[0] for name in block.header.fields}
        if change.component_type is DHCPSnoopingAttributes:
            found["trust_interfaces"] = "trust_interfaces"
        return found

    def writable(self, change: ComponentChange) -> bool:
        """Whether the change can be written without cutting ACEX off; one that can't is noted as unrendered."""
        names = {attribute.attribute_name for attribute in change.changed_attributes}
        if change.changed_attributes and not names & self.fields(change).keys():
            self.unrendered.append(change.path)
            return False
        current = self.current(change.path)
        wanted = plain(getattr(change.after, "ipv4", None))
        if (
            wanted
            and self.address_of(current) in self.management
            and str(wanted) != str(plain(getattr(current, "ipv4", None)))
        ):
            log.warning(f"{'.'.join(change.path)}: not patched, its address is a management connection of the node")
            self.unrendered.append(change.path)
            return False
        return True

    def current(self, path: list[str]) -> Any:
        """The interface the switch holds under the name the change is written to. Declared with another identity
        than the switch's (a port without `module_index`) the change is an add, which has no `before`."""
        if path[0] != "interfaces" or not self.desired.has(path):
            return None
        header = self.desired.lines[self.desired.span(path)[0]]
        return self.diff.observed.interfaces.get(header.removeprefix("interface "))

    def held(self, path: list[str]) -> list[str]:
        """The lines of the interface the switch holds under that name."""
        if self.current(path) is None:
            return []
        name = self.desired.lines[self.desired.span(path)[0]].removeprefix("interface ")
        if not self.observed.has(["interfaces", name]):
            return []
        start, end = self.observed.span(["interfaces", name])
        return self.observed.lines[start : end + 1]

    @staticmethod
    def address_of(component: Any) -> str | None:
        value = plain(getattr(component, "ipv4", None))
        return str(ipaddress.IPv4Interface(value).ip) if value else None

    def write(self, change: ComponentChange) -> None:
        before_count = len(self.blocks)
        rendered = self.desired
        if rendered.has(change.path):
            start, end = rendered.span(change.path)
            context = rendered.context(start, end)
            own = rendered.own(change.path, start, end)
            headed = rendered.headed(start, end)
            inside = [*context, rendered.lines[start]] if headed else context
            # A VLAN's two lines are spanned alike, and writing `vlan N` again changes nothing: both are written.
            # A component that is one line, as a user, has no lines per field to pick from.
            block = self.syntax.get(change.component_type)
            one_line = block is not None and block.header is not None and not headed
            if change.changed_attributes and change.component_type is not Vlan and not one_line:
                fields = self.fields(change)
                names = {fields.get(attribute.attribute_name) for attribute in change.changed_attributes}
                spans = [rendered.spans[(*change.path, n)] for n in names if n and (*change.path, n) in rendered.spans]
                own = [i for i in own if any(s <= i <= e for s, e in spans)]
            held = self.held(change.path)
            if not change.changed_attributes:
                # An add of an interface the switch has: a line it already holds is not written again.
                own = [i for i in own if rendered.lines[i] not in held]
            first, last = self.replaced(change, [rendered.lines[i] for i in own])
            if own or (headed and not change.changed_attributes):
                self.blocks += [*first, (inside, [rendered.lines[i] for i in own]), *last]
            else:
                self.blocks += last
        if change.component_type is DHCPSnoopingAttributes:
            self.trust(change)
        if len(self.blocks) == before_count:
            self.unrendered.append(change.path)

    def replaced(self, change: ComponentChange, body: list[str]) -> tuple[list, list]:
        """What removes the values a change replaces: before the new lines, `body`, are written, and after them."""
        changes = {a.attribute_name: (plain(a.before), plain(a.after)) for a in change.changed_attributes}
        first: list[tuple[list[str], list[str]]] = []
        last: list[tuple[list[str], list[str]]] = []
        if change.component_type is SystemConfig:
            if changes.get("domain_name", (None,))[0]:
                first.append(([], ["no ip domain name"]))
            # A second gateway is added next to the first, so the new one is there before the old one goes.
            if (old := changes.get("default_gateway", (None,))[0]) is not None:
                last.append(([], [f"no ip default-gateway {old}"]))
        elif change.component_type is DHCPSnoopingAttributes and "vlans" in changes:
            old, new = changes["vlans"]
            gone = sorted(set(old or []) - set(new))
            last += [([], [f"no ip dhcp snooping vlan {vlan}"]) for vlan in gone]
        elif change.path[0] == "interfaces" and (current := self.current(change.path)) is not None:
            header = [self.desired.lines[self.desired.span(change.path)[0]]]
            group = " channel-group "
            if any(line.startswith(group) for line in body) and any(
                line.startswith(group) and line not in body for line in self.held(change.path)
            ):
                first.append((header, [" no channel-group"]))
            old, new = plain(getattr(current, "ipv4", None)), plain(getattr(change.after, "ipv4", None))
            if old and new and str(old) != str(new) and any(line.startswith(" ip address ") for line in body):
                old, new = ipaddress.IPv4Interface(old), ipaddress.IPv4Interface(new)
                # An address is added next to the one there, unless both are in one subnet, which is refused.
                removal = (header, [f" no ip address {old.ip}"])
                (first if old.network.overlaps(new.network) else last).append(removal)
        return first, last

    def trust(self, change: ComponentChange) -> None:
        """Trusted ports are written in their interface sections, which a change of the snooping settings does not
        otherwise reach."""
        trusted = getattr(self.diff.observed.system.dhcp.snooping, "trust_interfaces", None) or {}
        for reference in (getattr(change.after, "trust_interfaces", None) or {}).values():
            path = reference.pointer.split(".", 1)
            if not self.desired.has(path):
                continue
            header = self.desired.lines[self.desired.span(path)[0]]
            if header.removeprefix("interface ") not in trusted:
                self.blocks.append(([header], [f" {TRUST}"]))

    # Removing

    def acl_header(self, rendered: Rendered, path: list[str]) -> str | None:
        return rendered.lines[rendered.span(path[:3])[0]] if rendered.has(path[:3]) else None

    def clear_acl_entries(self, written: list[ComponentChange], removed: list[ComponentChange]) -> None:
        """Take out the ACL entries that go or change, before anything is written: a priority holds one entry.
        An entry is removed by what it says, which takes every entry saying the same, so the others of those
        are put back."""
        affected: dict[str, set[str]] = defaultdict(set)
        gone_acls = {tuple(c.path) for c in removed if c.component_type is Ipv4AclAttributes}
        for change in written + removed:
            if change.component_type is not Ipv4AclEntryAttributes or change.before is None:
                continue
            if tuple(change.path[:3]) in gone_acls:
                continue
            name = change.path[2]
            if change in written:
                name = str(plain(self.diff.desired.acl.ipv4_acls[name].name))
            affected[name].add(str(plain(change.before.sequence_id)))

        for name, sequences in affected.items():
            path = ["acl", "ipv4_acls", name]
            header = self.acl_header(self.observed, path)
            entries = {
                str(key): self.observed.lines[self.observed.span([*path, "acl_entries", str(key)])[0]]
                for key in self.diff.observed.acl.ipv4_acls[name].acl_entries
                if self.observed.has([*path, "acl_entries", str(key)])
            }
            if header is None:
                continue
            gone = dict.fromkeys(PRIORITY.sub("", entries[s]).strip() for s in sorted(sequences) if s in entries)
            kept = [
                line for s, line in entries.items() if s not in sequences and PRIORITY.sub("", line).strip() in gone
            ]
            self.blocks.append(([header], [*(f" no {content}" for content in gone), *kept]))

    def free_vlan(self, change: ComponentChange, removed: list[ComponentChange]) -> bool:
        """The switch keeps a VLAN whose interface has an address. The address goes first when the interface is
        being removed as well, unless a management connection uses it; otherwise the VLAN is left, as unrendered."""
        vlan = plain(change.before.vlan_id)
        interface = self.diff.observed.interfaces.get(f"vlan {vlan}")
        address = self.address_of(interface)
        if address is None:
            return True
        path = ["interfaces", f"vlan {vlan}"]
        if address in self.management or not any(other.path == path for other in removed):
            log.warning(f"VLAN {vlan} is not removed: its interface has an address that stays")
            self.unrendered.append(change.path)
            return False
        self.blocks.append(([f"interface vlan {vlan}"], [" no ip address"]))
        return True

    def remove(self, change: ComponentChange, removed: list[ComponentChange], wanted: list[str]) -> None:
        if self.inside_removed(change, removed):
            return
        if change.component_type is Vlan and not self.free_vlan(change, removed):
            return
        start, end = self.observed.span(change.path)
        lines = [self.observed.lines[i] for i in range(start, end + 1)]
        negations: list[str] = []
        if change.component_type is Ipv4AclAttributes:
            negations = [f"no {lines[0]}"]
        elif change.component_type is DHCPSnoopingAttributes:
            negations = [f"no {line}" for line in lines if line.startswith("ip dhcp snooping")]
        elif rule := REMOVALS.get(change.component_type):
            pattern, replacement = rule
            negations = [match.expand(replacement) for line in lines if (match := re.fullmatch(pattern, line))]
        if negations:
            kept = [n for n in negations if not any(w == n[3:] or w.startswith(f"{n[3:]} ") for w in wanted)]
            if kept:
                self.blocks.append(([], kept))
        else:
            self.unrendered.append(change.path)
