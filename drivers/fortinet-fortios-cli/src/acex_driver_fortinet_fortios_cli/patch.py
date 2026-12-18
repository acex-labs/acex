from typing import Any

from acex_devkit.configdiffer import ComponentChange, ComponentDiffOp, Diff
from acex_devkit.drivers.mapper.patch import Patch, Rendered
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.models.codec_result import RenderMetadata, RenderResult
from acex_devkit.models.composed_configuration import NetworkInstance, TunnelInterface

from acex_driver_fortinet_fortios_cli.framing import untyped
from acex_driver_fortinet_fortios_cli.syntax import FORTIANALYZER_CLOUD, SYSLOG_SLOTS, Quoted

NTP_SERVERS = ["system", "ntp", "servers"]
SYSLOG_SERVERS = ["system", "logging", "remote_servers", "servers"]
COMMUNITIES = ["system", "snmp", "communities"]
SNMP_USERS = ["system", "snmp", "users"]
INTERFACES = ["interfaces"]
IPSEC_TUNNELS = ["ipsec", "tunnels"]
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
        # A tunnel that goes is deleted before any is added, since FortiOS takes one tunnel to a peer on an interface.
        if self.observed is not None:
            for change in sorted(self.removed_tunnels(), key=lambda c: self.observed.span(c.path)):
                self.remove_tunnel(change)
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
            for change in sorted(
                self.expressed(self.diff.removed, self.observed), key=lambda c: self.observed.span(c.path)
            ):
                self.remove(change)
        return RenderResult(payload="\n".join(self.joined()), metadata=RenderMetadata(unrendered=self.unrendered))

    def expressed(self, changes: list[ComponentChange], rendered: Rendered) -> list[ComponentChange]:
        """What is added or changed has lines of its own, unless its lines are those of what it is on: an augment
        is, and so is the place of an interface or a VLAN in the default network instance."""
        if rendered is self.desired:
            written = self.written_interfaces(changes)
            changes = [
                c for c in changes if not self.augmented(c) and not self.implied(c, written) and not self.empty_part(c)
            ]
        else:
            changes = [c for c in changes if not self.tunnel_removal(c)]
        return super().expressed(changes, rendered)

    @staticmethod
    def part_of_tunnel(change: ComponentChange) -> str | None:
        """`ike` or `child` when the change is of that part of an IPsec tunnel."""
        path = change.path
        return path[3] if path[:2] == IPSEC_TUNNELS and len(path) == 4 and path[3] in ("ike", "child") else None

    def empty_part(self, change: ComponentChange) -> bool:
        """An added part of a tunnel that states nothing, such as the child of a tunnel that has none."""
        return (
            self.part_of_tunnel(change) is not None
            and change.op == ComponentDiffOp.ADD
            and all(Tree.value(change.after, name) is None for name in type(change.after).model_fields)
        )

    def removed_tunnels(self) -> list[ComponentChange]:
        """The IPsec tunnels, and the children of those that stay, that are removed."""
        removed = [
            c
            for c in self.diff.removed
            if (c.path[:2] == IPSEC_TUNNELS and len(c.path) == 3 or self.part_of_tunnel(c) == "child")
            and self.observed.has(c.path)
        ]
        names = {c.path[2] for c in removed if len(c.path) == 3}
        return [c for c in removed if len(c.path) == 3 or c.path[2] not in names]

    def tunnel_removal(self, change: ComponentChange) -> bool:
        """Whether the removal is part of removing a tunnel, which takes its interface, and its place in the network
        instance, along."""
        path = change.path
        gone = {c.path[2] for c in self.diff.removed if c.path[:2] == IPSEC_TUNNELS and len(c.path) == 3}
        if path[:2] == IPSEC_TUNNELS:
            return len(path) >= 3 and (len(path) == 3 or path[2] in gone or self.part_of_tunnel(change) == "child")
        if path[:1] == INTERFACES and len(path) in (2, 3, 4):
            name = path[1]
        elif path[:3] == [*DEFAULT_INSTANCE, "interfaces"] and len(path) in (4, 5):
            name = path[3]
        else:
            return False
        return name in gone and isinstance(self.observed_entries(INTERFACES).get(name), TunnelInterface)

    def remove_tunnel(self, change: ComponentChange) -> None:
        """A tunnel is deleted by deleting its phase 2, then its phase 1, which takes its interface along."""
        name = change.path[2]
        tunnel = self.observed_entries(IPSEC_TUNNELS).get(name)
        has_child = tunnel is not None and any(value is not None for _, value in (tunnel.child or []))
        deletes = []
        if has_child:
            deletes.append(
                (["config vpn ipsec phase2-interface"], [f'{self.indent}delete "{Quoted().render(name)}-Phase2"'])
            )
        if len(change.path) == 3:
            deletes.append((["config vpn ipsec phase1-interface"], [f'{self.indent}delete "{Quoted().render(name)}"']))
        self.blocks += deletes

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
        if path[:1] == INTERFACES and len(path) in (3, 4) and path[2] == "ipsec_tunnel":
            return any(path[1] == interface.path[1] for interface in interfaces)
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
        if change.path[:2] == IPSEC_TUNNELS and len(change.path) == 3:
            return  # a tunnel has its lines in its IKE and its child
        fields = self.field_lines(change)
        if self.part_of_tunnel(change) == "child" and change.op == ComponentDiffOp.ADD:
            fields["phase1name"] = self.desired.spans[(*parent, "name")][0]
        if parent == SYSLOG_SERVERS:
            self.write_syslog(change, fields)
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
        else:
            # An SNMP community is among these: the stored configuration masks it, so which entry is which is unknown.
            self.unrendered.append(change.path)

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
