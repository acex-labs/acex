"""Between the layout of an iBOS configuration and the one the devkit mapper reads and writes.

iBOS closes each context with `exit`, ends with `!end`, and has no access or trunk mode: a port is a member of
VLANs (`vlan member 10,20`) and may have one of them untagged (`vlan untagged 10`). The mapper gets `switchport`
lines that say the same in the model's words:

- one VLAN, and that one untagged: an access port in it
- anything else: a trunk allowing the member VLANs, the untagged one as its native VLAN
- an aggregator: always a trunk, as the model has no access VLAN for one

A VLAN that is untagged without being a member is left as it is, and so reported as unmatched. So is every
address of an interface after the first: iBOS adds an address next to the one there, and the model holds one.

SNMP communities and trap receivers are lines of an `snmp-group version 2c`, and the MST settings lines of
`spanning-tree mst`. Each becomes a line of its own (`snmp-community`, `snmp-notify`, `mst ...`), and is put back
in its context on the way out. Named SNMP groups, writable communities and the MST region's name are left in place
and reported as unmatched. iBOS writes a port's STP priority and path cost on one line; the mapper gets two."""

import re
from dataclasses import dataclass

from acex_devkit.drivers.mapper.tokens import Vlans
from acex_devkit.models.codec_result import Span

MEMBER = re.compile(r" vlan member (\S+)")
UNTAGGED = re.compile(r" vlan untagged (\d+)")
MODE = " switchport mode "
ACCESS = " switchport access vlan "
ALLOWED = " switchport trunk allowed vlan "
NATIVE = " switchport trunk native vlan "
ADDRESS = " ip address "
# Read by no syntax, so the line it stands for is reported as unmatched.
SECONDARY = " secondary ip address "

SNMP_GROUP = "snmp-group version 2c"
MST = "spanning-tree mst"
# A community gives access to nothing without a view. This one is the whole MIB, under a name of ACEX's own.
VIEW = "acex-all"
VIEW_LINE = f"snmp view {VIEW} include .1"
# The settings of the whole MST region, other than its name.
MST_SETTINGS = "priority|hello-time|forward-time|max-age|transmit-holdcount|max-hops|revision"
# A context's lines, and the line of its own each of them stands for.
FLATTENED = {
    SNMP_GROUP: (
        (re.compile(r" community (\S+) read-only view \S+"), r"snmp-community \1"),
        (re.compile(r" notify (\S+) community (\S+) trap( udp-port \d+)?"), r"snmp-notify \1 community \2\3"),
    ),
    MST: (
        (re.compile(r" (instance \d+ (?:vlan|priority) \S+)"), r"mst \1"),
        (re.compile(rf" ((?:{MST_SETTINGS}) \d+)"), r"mst \1"),
    ),
}
# The same the other way, with the `no` forms.
GROUPED = {
    SNMP_GROUP: (
        (re.compile(r"snmp-community (\S+)"), rf"community \1 read-only view {VIEW}"),
        (re.compile(r"snmp-notify (\S+) community (\S+)( udp-port \d+)?"), r"notify \1 community \2 trap\3"),
        (re.compile(r"no snmp-community (\S+)"), r"no community \1"),
        (re.compile(r"no snmp-notify (\S+)"), r"no notify \1"),
    ),
    MST: ((re.compile(r"(no )?mst (.+)"), r"\1\2"),),
}
STP_BOTH = re.compile(r" spanning-tree instance default priority (\d+) path-cost (\d+)")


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


def switchport(members: list[int], untagged: int | None, aggregator: bool = False) -> list[str]:
    # The model has no access VLAN for an aggregator, so one is always read as a trunk.
    if members == [untagged] and not aggregator:
        return [f"{MODE}access", f"{ACCESS}{untagged}"]
    native = [f"{NATIVE}{untagged}"] if untagged is not None else []
    return [f"{MODE}trunk", f"{ALLOWED}{Vlans().render(members)}", *native]


def translate(line: str, rules: tuple) -> str | None:
    for pattern, replacement in rules:
        if found := pattern.fullmatch(line):
            return found.expand(replacement)
    return None


def flatten(header: tuple[str, int], body: list[tuple[str, int]]) -> list[tuple[str, int, str]]:
    """The lines of their own for a context's body, then the context holding what has none."""
    flat, rest = [], []
    for line, number in body:
        said = translate(line, FLATTENED[header[0]])
        if said is None:
            rest.append((line, number, line))
        else:
            flat.append((said, number, line))
    return flat + ([(header[0], header[1], header[0]), *rest] if rest else [])


def read(text: str) -> Read:
    source = text.splitlines()
    out: list[tuple[str, int, str]] = []
    i = 0
    while i < len(source):
        line, number = source[i], i + 1
        i += 1
        if line in FLATTENED:
            context = []
            while i < len(source) and source[i].startswith(" "):
                if source[i].strip() != "exit":
                    context.append((source[i], i + 1))
                i += 1
            out += flatten((line, number), context)
            continue
        if not line.startswith("interface "):
            if line.strip() not in ("", "!", "!end", "exit", VIEW_LINE) and not line.startswith("! version "):
                out.append((line, number, line))
            continue
        out.append((line, number, line))
        body = []
        while i < len(source) and source[i].startswith(" "):
            if source[i].strip() != "exit":
                body.append((source[i], i + 1))
            i += 1
        members, first, untagged, untagged_at = [], None, None, None
        for line_, n in body:
            if member := MEMBER.fullmatch(line_):
                members += Vlans().parse(member.group(1))
                first = first or (line_, n)
            elif found := UNTAGGED.fullmatch(line_):
                untagged, untagged_at = int(found.group(1)), n
        members = sorted(set(members))
        native = untagged if untagged in members else None
        addressed, aggregator = False, line.startswith("interface aggregator")
        for line_, n in body:
            if MEMBER.fullmatch(line_):
                if n == first[1]:
                    out += [(said, n, line_) for said in switchport(members, native, aggregator)]
            elif line_.startswith(ADDRESS):
                out.append((line_.replace(ADDRESS, SECONDARY) if addressed else line_, n, line_))
                addressed = True
            elif both := STP_BOTH.fullmatch(line_):
                out.append((f" spanning-tree instance default priority {both[1]}", n, line_))
                out.append((f" spanning-tree instance default path-cost {both[2]}", n, line_))
            elif not (n == untagged_at and native is not None):
                out.append((line_, n, line_))
    return Read([o[0] for o in out], [o[1] for o in out], [o[2] for o in out])


def membership(mode: str | None, access: int | None, allowed: list[int] | None, native: int | None) -> tuple:
    """The member VLANs and the untagged one that switchport settings stand for; (None, None) when they say none."""
    if mode == "trunk" or (mode is None and (allowed or native is not None)):
        members = sorted(set(allowed or []) | ({native} if native is not None else set()))
        return (members, native) if members else (None, None)
    return ([access], access) if access is not None else (None, None)


def vlan_lines(body: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """The `vlan` lines for the `switchport` lines of one interface, each with the number it stands for."""
    values: dict[str, tuple[str, int]] = {}
    for line, number in body:
        for prefix in (MODE, ACCESS, ALLOWED, NATIVE):
            if line.startswith(prefix):
                values[prefix] = line.removeprefix(prefix), number
    if not values:
        return []

    def value(prefix: str) -> str | None:
        return values[prefix][0] if prefix in values else None

    members, untagged = membership(
        value(MODE),
        int(value(ACCESS)) if value(ACCESS) else None,
        Vlans().parse(value(ALLOWED)) if value(ALLOWED) else None,
        int(value(NATIVE)) if value(NATIVE) else None,
    )
    if members is None:
        return []
    numbers = [number for _, number in values.values()]
    written = [(f" vlan member {Vlans().render(members)}", min(numbers))]
    if untagged is not None:
        at = values.get(NATIVE) or values.get(ACCESS) or (None, min(numbers))
        written.append((f" vlan untagged {untagged}", at[1]))
    return written


def write(text: str) -> tuple[str, dict[int, list[int]]]:
    """The mapper's `text` as the switch takes it, and where each of its lines (1-based) went."""
    lines = text.splitlines()
    out: list[str] = []
    numbers: dict[int, list[int]] = {}

    def add(line: str, *sources: int) -> None:
        out.append(line)
        for source in sources:
            numbers.setdefault(source, []).append(len(out))

    def context_of(line: str) -> str | None:
        return next((header for header, rules in GROUPED.items() if translate(line, rules) is not None), None)

    i = 0
    while i < len(lines):
        line, number = lines[i], i + 1
        i += 1
        if header := context_of(line):
            grouped = [(line, number)]
            # The mapper puts a blank line between what two syntaxes wrote.
            while i < len(lines) and (context_of(lines[i]) == header or lines[i] == ""):
                if lines[i]:
                    grouped.append((lines[i], i + 1))
                i += 1
            trailing = lines[i - 1] == ""
            if any(line_.startswith("snmp-community ") for line_, _ in grouped):
                add(VIEW_LINE)
            add(header)
            for line_, n in grouped:
                add(f" {translate(line_, GROUPED[header])}", n)
            add(" exit")
            if trailing:
                add("", i)
            continue
        if line.startswith("access-list "):
            add(line, number)
            while i < len(lines) and lines[i].startswith(" "):
                if lines[i].strip() != "exit":
                    add(lines[i], i + 1)
                i += 1
            add(" exit", number)
            continue
        if not line.startswith("interface "):
            add(line, number)
            continue
        add(line, number)
        body = []
        while i < len(lines) and lines[i].startswith(" "):
            if lines[i].strip() != "exit":
                body.append((lines[i], i + 1))
            i += 1
        switched = [(line_, n) for line_, n in body if line_.startswith(" switchport ")]
        translated = vlan_lines(switched)
        for line_, n in body:
            if not line_.startswith(" switchport "):
                add(line_, n)
            elif switched and n == switched[0][1]:
                for said, source in translated:
                    add(said, source, *(s for _, s in switched if s != source))
        add(" exit", number)
    return "\n".join(out), numbers
