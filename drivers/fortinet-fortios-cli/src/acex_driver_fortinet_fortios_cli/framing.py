import re
from dataclasses import dataclass

from acex_devkit.models.codec_result import Span, UnmatchedLine

# FortiOS closes every `config` with `end` and every `edit` with `next`, and indents four spaces a level. The devkit
# mapper nests by a one character indent and writes no closing line, so the codec reframes what it renders and what
# it parses: a render gets the closing lines and the four space indent, a parse loses them.
OPENERS = {"config": "end", "edit": "next"}
CLOSERS = frozenset(OPENERS.values())
STEP = "    "

# The mapper reads a collection at the top of the tree, and cannot put a header over it. An interface is read as one
# line of its own, `config system interface edit "x" vlan`, which here is two, and is written as such between the
# `config` and its `end`, shared by the interfaces that follow each other. What kind of interface it is, FortiOS says
# in a line of its body, `set type loopback`; that line moves into the header, where the mapper can tell the kinds
# apart. A tunnel is only one of ACEX's when it is the interface of an IPsec phase 1, which FortiOS names it for: the
# tunnels FortiOS keeps for itself (`ssl.root`) are the interface of none.
PHASE1_TABLE = "config vpn ipsec phase1-interface"
EDIT = re.compile(r'^edit (?P<name>"(?:[^"\\]|\\.)*")$')
INTERFACE_TABLE = "config system interface"
INTERFACE_TYPES = ("loopback", "vlan", "tunnel")
ENTRY = re.compile(
    rf'^(?P<table>{re.escape(INTERFACE_TABLE)}) (?P<edit>edit "(?:[^"\\]|\\.)*")'
    rf"(?: (?P<type>{'|'.join(INTERFACE_TYPES)}))?$"
)


def untyped(header: str) -> str:
    """An interface line without its type, which is how an entry the device already has is entered. Its type is set
    when it is added: set again with another setting, FortiOS takes the role back."""
    entry = ENTRY.match(header)
    return f"{entry['table']} {entry['edit']}" if entry else header


@dataclass
class Layout:
    """The text in the other framing, and where the lines went. Line numbers are 1-based. `numbers` maps a line
    of the mapper's text, the one without closing lines, to its line in FortiOS text, and `closers_after` lists,
    for a line of the mapper's text, the header lines whose closing lines follow it in FortiOS text, innermost
    first."""

    text: str
    numbers: dict[int, int]
    closers_after: dict[int, list[int]]

    def span(self, span: Span) -> Span:
        """A span of the mapper's text as it reads in FortiOS text, taking in the closing lines of the
        components it holds."""
        closers = sum(1 for header in self.closers_after.get(span.end, []) if header >= span.start)
        return Span(start=self.numbers[span.start], end=self.numbers[span.end] + closers, path=span.path)


def widen(line: str) -> str:
    """A line of the mapper's text with the four space indent FortiOS writes."""
    body = line.lstrip(" ")
    return STEP * (len(line) - len(body)) + body


def first_word(line: str) -> str:
    words = line.split(maxsplit=1)
    return words[0] if words else ""


def insert(text: str) -> Layout:
    """The mapper's `text` as FortiOS writes it: a closing line where each `config` and `edit` block ends, found
    from the indentation, and four spaces a level. An interface of its own line is written as the two it is."""
    lines = text.splitlines()
    out: list[str] = []
    numbers: dict[int, int] = {}
    closers_after: dict[int, list[int]] = {}
    # A block's level, its closing line, and the line of the mapper's text it opens, if it has one there.
    open_blocks: list[tuple[int, str, int | None]] = []
    in_table = False

    def close(depth: int, after: int) -> None:
        while open_blocks and open_blocks[-1][0] >= depth:
            level, closer, header = open_blocks.pop()
            out.append(STEP * level + closer)
            if header is not None:
                closers_after.setdefault(after, []).append(header)

    for number, line in enumerate(lines, start=1):
        body = line.lstrip(" ")
        level = len(line) - len(body)
        entry = ENTRY.match(body) if level == 0 else None
        if not body:
            out.append(widen(line))
            numbers[number] = len(out)
            continue
        if in_table and level == 0 and entry is None:
            close(0, number - 1)
            in_table = False
        if entry and not in_table:
            close(0, number - 1)
            out.append(INTERFACE_TABLE)
            open_blocks.append((0, "end", None))
            in_table = True
        level += in_table
        close(level, number - 1)
        written = entry["edit"] if entry else body
        out.append(STEP * level + written)
        numbers[number] = len(out)
        if entry and entry["type"]:
            out.append(f"{STEP * (level + 1)}set type {entry['type']}")
        if first_word(written) in OPENERS:
            open_blocks.append((level, OPENERS[first_word(written)], number))
    close(0, len(lines))
    return Layout("\n".join(out) + ("\n" if text.endswith("\n") else ""), numbers, closers_after)


def phase1_names(lines: list[str]) -> set[str]:
    """The quoted names of the IPsec phase 1 entries."""
    names: set[str] = set()
    inside = False
    for line in lines:
        body = line.strip()
        if line == PHASE1_TABLE:
            inside = True
        elif inside and line == "end":
            inside = False
        elif inside and line.startswith(STEP) and not line.startswith(STEP * 2) and (entry := EDIT.match(body)):
            names.add(entry["name"])
    return names


def entry_type(lines: list[str], index: int, tunnels: set[str] = frozenset()) -> tuple[str, int] | None:
    """The type an entry gives itself with `set type`, and the line it does so on. A tunnel that is no phase 1's has
    none."""
    indent = len(lines[index]) - len(lines[index].lstrip(" "))
    for later in range(index + 1, len(lines)):
        body = lines[later].lstrip(" ")
        depth = len(lines[later]) - len(body)
        if depth <= indent:
            return None
        if depth == indent + len(STEP) and body.startswith("set type "):
            kind = body.removeprefix("set type ").strip()
            entry = EDIT.match(lines[index].strip())
            if kind == "tunnel" and not (entry and entry["name"] in tunnels):
                return None
            return kind, later
    return None


def remove(text: str) -> Layout:
    """FortiOS `text` as the mapper reads it: without closing lines, one space a level, and an interface on a line of
    its own."""
    lines = text.splitlines()
    tunnels = phase1_names(lines)
    kept: list[str] = []
    numbers: dict[int, int] = {}
    closers_after: dict[int, list[int]] = {}
    open_blocks: list[int | None] = []
    in_table = False
    moved: set[int] = set()
    for index, line in enumerate(lines):
        number = index + 1
        body = line.lstrip(" ")
        if body.strip() in CLOSERS:
            if open_blocks and kept:
                header = open_blocks.pop()
                if header is None:
                    in_table = False
                else:
                    closers_after.setdefault(len(kept), []).append(header)
            continue
        if index in moved:
            continue
        if line == INTERFACE_TABLE and not in_table:
            in_table = True
            open_blocks.append(None)
            continue
        level = (len(line) - len(body)) // len(STEP) - in_table
        if in_table and level == 0 and first_word(body) == "edit":
            found = entry_type(lines, index, tunnels)
            kind = found[0] if found and found[0] in INTERFACE_TYPES else None
            if kind:
                moved.add(found[1])
            kept.append(f"{INTERFACE_TABLE} {body}" + (f" {kind}" if kind else ""))
        else:
            kept.append(" " * level + body)
        numbers[len(kept)] = number
        if first_word(body) in OPENERS:
            open_blocks.append(len(kept))
    return Layout("\n".join(kept) + ("\n" if text.endswith("\n") else ""), numbers, closers_after)


def reframe(unmatched: UnmatchedLine) -> UnmatchedLine:
    """An unmatched line of the mapper's text as FortiOS reads: four spaces a level, and an interface on the
    two lines it is written on."""
    chain: list[str] = []
    in_table = False
    for text in [*unmatched.parents, unmatched.line]:
        body = text.lstrip(" ")
        level = len(text) - len(body)
        entry = ENTRY.match(body) if level == 0 else None
        if entry:
            chain += [INTERFACE_TABLE, STEP + entry["edit"]]
            in_table = True
        else:
            chain.append(STEP * (level + in_table) + body)
    return UnmatchedLine(line=chain[-1], parents=chain[:-1])
