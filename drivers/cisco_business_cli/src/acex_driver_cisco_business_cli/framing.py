"""Between the layout of a Cisco Business configuration and the indented one the devkit mapper reads and writes.

The switch lists VLAN ids in a `vlan database` section but names a VLAN under `interface vlan N`, writes ACL
entries without indentation, closes sections with `exit` and gives DHCP snooping one line per VLAN. The mapper
gets `vlan-name N X` lines of its own for the names, indented ACL entries, no `exit` and one snooping line.

On the way back the name sections come after the `vlan` lines, default gateway lines go last, after the
interface they are reached through, and an ACL is closed with `exit`, as the switch writes it, and so is the
last interface before a line that is no interface: in an interface section some global commands are read as
the interface's (`ip dhcp snooping`)."""

import re
from dataclasses import dataclass

from acex_devkit.drivers.mapper.tokens import Vlans
from acex_devkit.models.codec_result import Span

VLAN_INTERFACE = re.compile(r"interface vlan (\d+)")
VLAN_NAME = re.compile(r"(no )?vlan-name (\d+)(?: (.+))?")
SNOOPING_VLAN = re.compile(r"((?:no )?ip dhcp snooping vlan) (\S+)")
ACL = re.compile(r"ip access-list ")
BANNER = re.compile(r"banner \S+ (\^C|\S)$")
SECTION = re.compile(r"(?:interface|ip access-list) ")
GATEWAY = re.compile(r"(?:no )?ip default-gateway ")
VLAN_LINE = re.compile(r"(?:no )?vlan \d")


@dataclass
class Read:
    """The mapper's text, and for each of its lines the line of the switch's text it came from and what that said."""

    lines: list[str]
    sources: list[int]
    originals: list[str]

    @property
    def text(self) -> str:
        return "\n".join(self.lines) + ("\n" if self.lines else "")

    def span(self, span: Span) -> Span:
        numbers = self.sources[span.start - 1 : span.end]
        return Span(start=min(numbers), end=max(numbers), path=span.path)

    def original(self, line: str) -> str:
        return self.originals[self.lines.index(line)] if line in self.lines else line


def read(text: str) -> Read:
    source = text.splitlines()
    out: list[tuple[str, int, str]] = []
    in_acl, delimiter, i = False, None, 0

    def keep(line: str, number: int, original: str | None = None) -> None:
        out.append((line, number, source[number - 1] if original is None else original))

    snooping: list[int] = []
    while i < len(source):
        line, number = source[i], i + 1
        i += 1
        if delimiter is not None:
            keep(line, number)
            delimiter = None if line.rstrip().endswith(delimiter) else delimiter
        elif banner := BANNER.match(line):
            keep(line, number)
            delimiter = banner.group(1)
        elif line.strip() in ("exit", "vlan database"):
            in_acl = False
        elif ACL.match(line):
            in_acl = True
            keep(line, number)
        elif in_acl and line.startswith(("permit ", "deny ")):
            keep(f" {line}", number)
        elif snoop := SNOOPING_VLAN.fullmatch(line):
            if not snooping:
                keep(line, number)
                at = len(out) - 1
            snooping += Vlans().parse(snoop.group(2))
            out[at] = (f"{snoop.group(1)} {Vlans().render(snooping)}", out[at][1], out[at][2])
        elif vlan := VLAN_INTERFACE.fullmatch(line):
            body = []
            while i < len(source) and source[i].startswith(" "):
                body.append((source[i], i + 1))
                i += 1
            rest = [(line_, n) for line_, n in body if not line_.startswith(" name ")]
            for line_, n in body:
                if line_.startswith(" name "):
                    keep(f"vlan-name {vlan.group(1)} {line_.removeprefix(' name ')}", n)
            # A section holding only the name is not an interface anyone declared.
            if rest or not body:
                keep(line, number)
                for line_, n in rest:
                    keep(line_, n)
        else:
            in_acl = False
            keep(re.sub(r"^(ip name-server)\s+", r"\1 ", line), number)
    return Read([o[0] for o in out], [o[1] for o in out], [o[2] for o in out])


def write(text: str) -> tuple[str, dict[int, list[int]]]:
    """The mapper's `text` as the switch takes it, and where each of its lines (1-based) went."""
    lines = text.splitlines()
    names: dict[str, tuple[int, str]] = {}
    interfaces = set()
    for number, line in enumerate(lines, 1):
        if name := VLAN_NAME.fullmatch(line):
            names[name.group(2)] = number, " no name" if name.group(1) else f" name {name.group(3)}"
        elif interface := VLAN_INTERFACE.fullmatch(line):
            interfaces.add(interface.group(1))

    out: list[str] = []
    numbers: dict[int, list[int]] = {}
    delimiter = None
    section = None
    unnamed: list[tuple[int, str]] = []  # names to write in sections of their own, once the `vlan` lines are done
    gateways: list[tuple[int, str]] = []

    def add(line: str, number: int) -> None:
        nonlocal section
        if delimiter is None and line != "!" and not line.startswith(" "):
            opens = SECTION.match(line)
            opens = opens and opens.group(0)
            # Only one interface section may follow another without being closed.
            if section and (section, opens) != ("interface ", "interface "):
                out.append("exit")
            section = opens
        out.append(line)
        numbers.setdefault(number, []).append(len(out))

    def name_sections() -> None:
        separated = bool(out) and out[-1] == "!"
        for number, vlan in unnamed:
            add(f"interface vlan {vlan}", number)
            add(names[vlan][1], names[vlan][0])
        if unnamed and separated:
            add("!", unnamed[-1][0])
        unnamed.clear()

    for number, line in enumerate(lines, 1):
        if delimiter is None and not (line == "!" or VLAN_NAME.fullmatch(line) or VLAN_LINE.match(line)):
            name_sections()
        if delimiter is not None:
            add(line, number)
            delimiter = None if line.rstrip().endswith(delimiter) else delimiter
        elif banner := BANNER.match(line):
            add(line, number)
            delimiter = banner.group(1)
        elif name := VLAN_NAME.fullmatch(line):
            if (vlan := name.group(2)) not in interfaces:  # otherwise written inside its section
                unnamed.append((number, vlan))
        elif GATEWAY.match(line):
            gateways.append((number, line))
        elif interface := VLAN_INTERFACE.fullmatch(line):
            add(line, number)
            if named := names.get(interface.group(1)):
                add(named[1], named[0])
        elif snoop := SNOOPING_VLAN.fullmatch(line):
            for vlan in Vlans().parse(snoop.group(2)):
                add(f"{snoop.group(1)} {vlan}", number)
        elif line != "!" or (out and out[-1] != "!"):
            add(line, number)
    name_sections()
    for number, line in gateways:
        add(line, number)
    while out and out[-1] == "!":
        out.pop()
    return "\n".join(out), numbers
