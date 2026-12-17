from typing import Any

from acex_devkit.configdiffer import ComponentChange, ComponentDiffOp, Diff
from acex_devkit.drivers.mapper.patch import Patch, Rendered
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.models.codec_result import RenderMetadata, RenderResult
from acex_devkit.models.composed_configuration import NetworkInstance
from acex_devkit.models.reference import Metadata, Reference

from acex_driver_fortinet_fortios_cli.framing import untyped
from acex_driver_fortinet_fortios_cli.syntax import FORTIANALYZER_CLOUD, SYSLOG_SLOTS, Quoted

NTP_SERVERS = ["system", "ntp", "servers"]
SYSLOG_SERVERS = ["system", "logging", "remote_servers", "servers"]
COMMUNITIES = ["system", "snmp", "communities"]
SNMP_USERS = ["system", "snmp", "users"]
INTERFACES = ["interfaces"]
PREFIX_LISTS = ["routing_policy", "prefix_lists"]
ROUTE_POLICIES = ["routing_policy", "policies"]
AUGMENTS = "augments"
DEFAULT_INSTANCE = ["network_instances", NetworkInstance.DEFAULT]

# The port FortiOS sends syslog to unless told otherwise.
SYSLOG_PORT = 514

# The VDOM FortiOS puts a new interface in, and requires one for.
VDOM = "root"

# A table entry FortiOS numbers itself.
NEW_ENTRY = "edit 0"


class FortinetFortiOSPatch(Patch):
    """The mapper's patch as FortiOS takes it.

    What is added or changed is sent as its `set` lines, under the `config` and `edit` lines they stand in. FortiOS
    has no `no`, and `unset` restores a factory default, which a read then shows as a value of its own, so a setting is
    never removed. Only what is a thing of its own is: an NTP server with `delete`, a syslog server by disabling its
    setting. Whatever there is no line for is listed as unrendered."""

    def __init__(self, mapper: Any, diff: Diff, context: Any):
        super().__init__(mapper, diff, context)
        self.indent = mapper.indent
        self.syslog_in_use = set(self.observed_entries(SYSLOG_SERVERS))
        self.new_ntp_servers = 0

    def render(self) -> RenderResult[str]:
        # Additions first: FortiOS refuses to delete the last custom NTP server, so a new one has to be there already.
        if self.desired is not None:
            changes = self.diff.added + self.diff.changed
            holders = self.augment_holders(changes)
            written = self.expressed([change for change in changes if change not in holders], self.desired)
            for change in sorted(written, key=lambda c: self.desired.span(c.path)):
                self.write(change)
            for change in holders:
                self.write_held(change)
            self.write_augments(changes, {tuple(change.path) for change in written + holders})
        if self.observed is not None:
            removed = sorted(self.expressed(self.diff.removed, self.observed), key=self.removal_order)
            for change in removed:
                if not (self.in_routing_policy(change.path) and self.inside_removed(change, removed)):
                    self.remove(change)
        return RenderResult(payload="\n".join(self.joined()), metadata=RenderMetadata(unrendered=self.unrendered))

    def expressed(self, changes: list[ComponentChange], rendered: Rendered) -> list[ComponentChange]:
        """What is added or changed has lines of its own, unless its lines are those of what it is on: an augment
        is, and so is a reference, and the place of an interface or a VLAN in the default network instance."""
        changes = [c for c in changes if not self.referring(c)]
        if rendered is self.desired:
            written = self.written_interfaces(changes)
            changes = [c for c in changes if not self.augmented(c) and not self.implied(c, written)]
        return super().expressed(changes, rendered)

    @classmethod
    def referring(cls, change: ComponentChange) -> bool:
        """Whether the change is of a reference in a route map, or of what one holds. It is written as a line of the
        statement it is in."""
        held = change.before if change.after is None else change.after
        return cls.in_routing_policy(change.path) and isinstance(held, (Reference, Metadata))

    @staticmethod
    def in_routing_policy(path: list[str]) -> bool:
        return path[:2] in (PREFIX_LISTS, ROUTE_POLICIES)

    def removal_order(self, change: ComponentChange) -> tuple[bool, tuple[int, int]]:
        """A route map goes before the prefix lists it names, which FortiOS does not delete while one uses them."""
        return change.path[:2] != ROUTE_POLICIES, self.observed.span(change.path)

    def augment_holders(self, changes: list[ComponentChange]) -> list[ComponentChange]:
        """The changes of a component that has no lines of its own and holds augments that have, such as the logging
        settings, where FortiAnalyzer Cloud is the only thing FortiOS has a line for."""
        return [
            c
            for c in changes
            if c.op in (ComponentDiffOp.ADD, ComponentDiffOp.CHANGE)
            and not self.desired.has(c.path)
            and any(path[:-2] == tuple(c.path) and path[-2] == AUGMENTS for path in self.desired.spans)
        ]

    def write_held(self, change: ComponentChange) -> None:
        """What the augments of such a component hold; whatever else changed on it has no line."""
        self.write(change)
        names = {attribute.attribute_name for attribute in change.changed_attributes}
        if names - {AUGMENTS} and change.path not in self.unrendered:
            self.unrendered.append(change.path)

    @staticmethod
    def augmented(change: ComponentChange) -> bool:
        return len(change.path) > 2 and change.path[-2] == AUGMENTS

    def written_interfaces(self, changes: list[ComponentChange]) -> list[ComponentChange]:
        return [c for c in changes if c.path[:1] == INTERFACES and len(c.path) == 2 and self.desired.has(c.path)]

    @staticmethod
    def implied(change: ComponentChange, interfaces: list[ComponentChange]) -> bool:
        """Whether the change is the interface being in the default network instance, which a FortiGate always has,
        or the VLAN it is on, which FortiOS holds as the number the interface carries and has no line for."""
        path = change.path
        if path == DEFAULT_INSTANCE:
            return change.op == ComponentDiffOp.ADD and bool(interfaces)
        if path[:3] == [*DEFAULT_INSTANCE, "interfaces"] and len(path) in (4, 5):
            return any(path[3] == interface.path[1] for interface in interfaces)
        if path[:3] == [*DEFAULT_INSTANCE, "vlans"] and len(path) == 4:
            number = Tree.value(change.after, "vlan_id")
            return number is not None and any(Tree.value(i.after, "vlan_id") == number for i in interfaces)
        return False

    def write_augments(self, changes: list[ComponentChange], written: set[tuple[str, ...]]) -> None:
        """What an augment holds, for what it is on, unless what it is on is written whole or by its changes."""
        done: set[tuple[str, ...]] = set()
        for change in changes:
            target = tuple(change.path[:-2])
            if not self.augmented(change) or target in written | done:
                continue
            done.add(target)
            fields = {
                path[-1]: start
                for path, (start, _) in self.desired.spans.items()
                if path[:-2] == target and path[-2] == AUGMENTS
            }
            self.blocks += self.entered(self.field_blocks(fields))

    def write(self, change: ComponentChange) -> None:
        parent = change.path[:-1]
        fields = self.field_lines(change)
        if parent == SYSLOG_SERVERS:
            self.write_syslog(change, fields)
            return
        if parent in (PREFIX_LISTS, ROUTE_POLICIES) and change.op == ComponentDiffOp.ADD:
            fields = self.enter(change, fields)
            if not fields:
                return
        if not fields or (parent == SNMP_USERS and self.unwritable(change, fields)):
            self.unrendered.append(change.path)
            return
        blocks = self.field_blocks(fields)
        if parent == INTERFACES:
            if change.op == ComponentDiffOp.ADD:
                blocks[0][1].insert(0, f'{self.indent}set vdom "{VDOM}"')
            else:
                blocks = self.entered(blocks)
        if parent in (NTP_SERVERS, COMMUNITIES):
            self.number_entry(change, blocks[0][0])
        if parent == NTP_SERVERS and change.op == ComponentDiffOp.ADD:
            if not self.new_ntp_servers:
                self.blocks.append((blocks[0][0][:1], [f"{self.indent}set type custom"]))
            self.new_ntp_servers += 1
        self.blocks += blocks

    def enter(self, change: ComponentChange, fields: dict[str, int]) -> dict[str, int]:
        """A new list or route map is opened by its own line, which its lines and its entries are under; a list with
        nothing else is opened and left empty. Returns the fields that are lines inside it."""
        start, _ = self.desired.span(change.path)
        self.blocks.append(([*self.headers(self.desired, start), self.desired.lines[start]], []))
        return {name: index for name, index in fields.items() if index != start}

    @staticmethod
    def entered(blocks: list[tuple[list[str], list[str]]]) -> list[tuple[list[str], list[str]]]:
        """The blocks for interfaces the device has, which are entered by name."""
        return [([untyped(header) for header in headers], lines) for headers, lines in blocks]

    def field_blocks(self, fields: dict[str, int]) -> list[tuple[list[str], list[str]]]:
        """The lines of `fields` in the order the syntax has them, each under the headers they sit in."""
        blocks: list[tuple[list[str], list[str]]] = []
        for index in sorted(set(fields.values())):
            headers = self.headers(self.desired, index)
            if not blocks or blocks[-1][0] != headers:
                blocks.append((headers, []))
            blocks[-1][1].append(self.desired.lines[index])
        return blocks

    def field_lines(self, change: ComponentChange) -> dict[str, int]:
        """The line of each field to send: those the change names, or all the component has. A change to the
        augments is sent whole, since they are compared whole."""
        names = {attribute.attribute_name for attribute in change.changed_attributes}
        fields: dict[str, int] = {}
        for path, (start, _) in self.desired.spans.items():
            if list(path[:-1]) == change.path and path[-1] != AUGMENTS and (not names or path[-1] in names):
                fields[path[-1]] = start
            elif list(path[:-2]) == change.path and path[-2] == AUGMENTS and (not names or AUGMENTS in names):
                fields[f"{AUGMENTS}.{path[-1]}"] = start
        return fields

    @staticmethod
    def unwritable(change: ComponentChange, fields: dict[str, int]) -> bool:
        """Whether a declared value has no line to be written in. A user sent without its privacy protocol would be
        left with the one FortiOS defaults to."""
        names = {attribute.attribute_name for attribute in change.changed_attributes}
        if not names:
            names = {name for name in type(change.after).model_fields if Tree.value(change.after, name) is not None}
        own = {*change.after.identity_fields, *getattr(change.after, "derived_fields", ())}
        return bool(names - set(fields) - own)

    def number_entry(self, change: ComponentChange, headers: list[str]) -> None:
        """Make the last header the `edit` of the entry the device has, or of a new one."""
        entry = headers[-1]
        number = NEW_ENTRY if change.op == ComponentDiffOp.ADD else f"edit {self.observed_key(change)}"
        headers[-1] = entry.replace(entry.strip(), number)

    def write_syslog(self, change: ComponentChange, fields: dict[str, int]) -> None:
        new = change.op == ComponentDiffOp.ADD
        port = Tree.value(change.after, "port")
        if port is None and not new:
            port = Tree.value(change.before, "port")
        # FortiOS asks to confirm any change to a setting with another port, and without an answer puts the port back.
        if port not in (None, SYSLOG_PORT) or not fields:
            self.unrendered.append(change.path)
            return
        slot = (
            next((slot for slot in SYSLOG_SLOTS if slot not in self.syslog_in_use), None)
            if new
            else self.observed_key(change)
        )
        if slot is None:
            self.unrendered.append(change.path)
            return
        self.syslog_in_use.add(slot)
        lines = {name: self.desired.lines[index] for name, index in fields.items()}
        if new:
            # A disabled setting keeps what it held before, so what is left out is put back to its default.
            defaults = {
                "host": "",
                "port": f"{self.indent}set port {SYSLOG_PORT}",
                "transport": f"{self.indent}set mode udp",
                "source_address": f"{self.indent}unset source-ip",
            }
            body = [f"{self.indent}set status enable", *(lines.get(name, line) for name, line in defaults.items())]
        else:
            body = [lines[name] for name in sorted(lines, key=fields.get)]
        self.blocks.append(([f"config log {slot} setting"], body))

    def remove(self, change: ComponentChange) -> None:
        parent, key = change.path[:-1], change.path[-1]
        if parent == SYSLOG_SERVERS:
            # Unless a new server has taken the setting over.
            self.blocks.append(([f"config log {key} setting"], [f"{self.indent}set status disable"]))
        elif parent == NTP_SERVERS and self.ntp_servers_left():
            start, _ = self.observed.span(change.path)
            entry = self.observed.lines[start]
            self.blocks.append((self.headers(self.observed, start), [entry.replace(entry.strip(), f"delete {key}")]))
        elif parent == SNMP_USERS:
            start, _ = self.observed.span(change.path)
            entry = self.observed.lines[start]
            quoted = Quoted().render(key)
            self.blocks.append(
                (self.headers(self.observed, start), [entry.replace(entry.strip(), f'delete "{quoted}"')])
            )
        elif self.in_routing_policy(change.path) and len(change.path) in (3, 5):
            self.remove_entry(change)
        else:
            # An SNMP community is among these: the stored configuration masks it, so which entry is which is unknown.
            self.unrendered.append(change.path)

    def remove_entry(self, change: ComponentChange) -> None:
        """A prefix list or a route map is deleted by its name, an entry of one by its number."""
        start, _ = self.observed.span(change.path)
        entry = self.observed.lines[start]
        if len(change.path) == 3:
            target = f'"{Quoted().render(Tree.value(change.before, "name"))}"'
        else:
            target = Tree.value(change.before, "sequence")
        self.blocks.append((self.headers(self.observed, start), [entry.replace(entry.strip(), f"delete {target}")]))

    def ntp_servers_left(self) -> int:
        removed = [change for change in self.diff.removed if change.path[:-1] == NTP_SERVERS]
        return len(self.observed_entries(NTP_SERVERS)) - len(removed) + self.new_ntp_servers

    def observed_entries(self, path: list[str]) -> dict[str, Any]:
        return Tree.walk(self.diff.observed, tuple(path)) or {}

    def observed_key(self, change: ComponentChange) -> str:
        """The key on the device of the entry a change is for; the change's own path holds the declared key."""

        def identity(entry):
            return [Tree.value(entry, field) for field in entry.identity_fields]

        entries = self.observed_entries(change.path[:-1])
        return next(key for key, entry in entries.items() if identity(entry) == identity(change.before))

    @staticmethod
    def headers(rendered: Rendered, index: int) -> list[str]:
        """The lines that line `index` is nested under, outermost first. A table such as `config ntpserver` opens one
        that no component spans."""
        depth = rendered.mapper.depth(rendered.lines[index])
        headers: list[str] = []
        for line in reversed(rendered.lines[:index]):
            if rendered.mapper.depth(line) < depth:
                headers.insert(0, line)
                depth = rendered.mapper.depth(line)
        return headers

    def joined(self) -> list[str]:
        """Each header written once for the lines that follow each other under it, except `edit 0`, which is a new
        entry each time it is written. FortiAnalyzer Cloud comes last: saved enabled, it asks whether to connect, and a
        question takes away the lines sent after it."""
        lines: list[str] = []
        current: list[str] = []
        for headers, body in sorted(self.blocks, key=lambda block: block[0][:1] == [FORTIANALYZER_CLOUD]):
            common = 0
            while (
                common < min(len(headers), len(current))
                and headers[common] == current[common]
                and headers[common].strip() != NEW_ENTRY
            ):
                common += 1
            lines += headers[common:] + body
            current = headers
        return lines
