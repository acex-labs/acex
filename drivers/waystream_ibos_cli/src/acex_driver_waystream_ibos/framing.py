"""Between the layout of an iBOS configuration and the one the devkit mapper reads and writes.

iBOS closes each interface with `exit`, ends with `!end`, and has no access or trunk mode: a port is a member of
VLANs (`vlan member 10,20`) and may have one of them untagged (`vlan untagged 10`). The mapper gets `switchport`
lines that say the same in the model's words:

- one VLAN, and that one untagged: an access port in it
- anything else: a trunk allowing the member VLANs, the untagged one as its native VLAN

A VLAN that is untagged without being a member is left as it is, and so reported as unmatched. So is every
address of an interface after the first: iBOS adds an address next to the one there, and the model holds one."""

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


def switchport(members: list[int], untagged: int | None) -> list[str]:
    if members == [untagged]:
        return [f"{MODE}access", f"{ACCESS}{untagged}"]
    native = [f"{NATIVE}{untagged}"] if untagged is not None else []
    return [f"{MODE}trunk", f"{ALLOWED}{Vlans().render(members)}", *native]


def read(text: str) -> Read:
    source = text.splitlines()
    out: list[tuple[str, int, str]] = []
    i = 0
    while i < len(source):
        line, number = source[i], i + 1
        i += 1
        if not line.startswith("interface "):
            if line.strip() not in ("", "!", "!end", "exit") and not line.startswith("! version "):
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
        addressed = False
        for line_, n in body:
            if MEMBER.fullmatch(line_):
                if n == first[1]:
                    out += [(said, n, line_) for said in switchport(members, native)]
            elif line_.startswith(ADDRESS):
                out.append((line_.replace(ADDRESS, SECONDARY) if addressed else line_, n, line_))
                addressed = True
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

    i = 0
    while i < len(lines):
        line, number = lines[i], i + 1
        i += 1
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
