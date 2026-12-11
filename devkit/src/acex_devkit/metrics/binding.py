"""Where each metric of the catalog comes from, per source and platform.

The bindings are declared in YAML, one file per domain under `bindings/`, organized per metric so that every vendor
of one metric is seen together:

    system.uptime:
      snmp:
        - oid: 1.3.6.1.2.1.1.3.0          # SNMPv2-MIB::sysUpTime, any vendor
          scale: 0.01                     # hundredths of a second
        - match: {vendor: cisco}
          oid: ...

A rule without `match` holds for every platform; of the rules that hold for a node, the most specific wins: the one
for its model, then its OS version, then its OS, then its vendor. A version is a range in the OS's own notation, as
its version scheme reads it (`match: {os: cisco_nxos, version: ">=9.3(1), <10.2.1"}`), so a release that changed
an OID is a rule beside the OS's rule, and two ranges of one OS may not overlap. Collecting writes what a binding
reads under the metric's own name, so reading needs to know neither the source nor the vendor.
"""

import math
from collections.abc import Iterable, Iterator
from enum import StrEnum
from importlib import resources
from pathlib import Path
from typing import Annotated, ClassVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator

from acex_devkit import device_types, os_versions  # noqa: F401  (registers the version schemes)
from acex_devkit.metrics.catalog import COMMON_LABELS, MetricCatalog
from acex_devkit.models.metrics import MetricDefinition, MetricKind
from acex_devkit.models.os_version import OsVersion, OsVersionScheme
from acex_devkit.models.platform import OS, Vendor

#: An OID in numbers, so that telegraf needs no MIB files: the MIB's name goes in a comment.
NUMERIC_OID = r"^\d+(\.\d+)+$"


class MetricSource(StrEnum):
    """A way to collect a metric, written as the tag `source` with each value."""

    icmp = "icmp"
    snmp = "snmp"
    mdt = "mdt"


class NodePlatform(BaseModel):
    """What a node is, as far as choosing a binding goes."""

    vendor: Vendor | None = None
    os: OS | None = None
    #: As the device reports it; a rule for a range of versions holds only for a version its OS's scheme can compare.
    os_version: str | None = None
    model: str | None = None


class VersionRange:
    """The versions of one OS between two bounds, each written in the OS's own notation: `>=9.3(1)`, `<10.2.1`, or
    both, `>=7.0.0, <7.4.0`; `==7.2.5` is one version. Bounds are compared by the OS's version scheme."""

    OPERATORS = (">=", "<=", "==", ">", "<")

    def __init__(self, os: OS, text: str):
        self.scheme = OsVersionScheme.for_os(os)
        if self.scheme is None:
            raise ValueError(f"{os} has no version scheme, so its versions cannot be compared")
        #: Each bound as (version, inclusive), or None for no bound.
        self.lower: tuple[OsVersion, bool] | None = None
        self.upper: tuple[OsVersion, bool] | None = None
        for part in (part.strip() for part in text.split(",")):
            operator = next((o for o in self.OPERATORS if part.startswith(o)), None)
            if operator is None:
                raise ValueError(f"{part!r} is not a bound: >=, >, <=, < or == and a version")
            version = self.parse(part.removeprefix(operator).strip())
            if version is None:
                raise ValueError(f"{part!r}: not a version {os} can compare")
            if operator[0] in ">=" and (self.lower is not None or operator == "==" and self.upper is not None):
                raise ValueError(f"{text!r} has two lower bounds")
            if operator[0] in "<=" and self.upper is not None:
                raise ValueError(f"{text!r} has two upper bounds")
            if operator[0] in ">=":
                self.lower = (version, operator != ">")
            if operator[0] in "<=":
                self.upper = (version, operator != "<")

    def parse(self, raw: str) -> OsVersion | None:
        try:
            return self.scheme.normalize(raw)
        except ValueError:
            return None

    def holds(self, raw: str | None) -> bool:
        """Whether a version reported by a device is in the range; one that cannot be compared is not."""
        version = self.parse(raw) if raw else None
        return (
            version is not None and self.below(self.lower, (version, True)) and self.below((version, True), self.upper)
        )

    def overlaps(self, other: "VersionRange") -> bool:
        return self.below(self.lower, other.upper) and self.below(other.lower, self.upper)

    @staticmethod
    def below(lower: tuple[OsVersion, bool] | None, upper: tuple[OsVersion, bool] | None) -> bool:
        """Whether a version can be at or above `lower` and at or below `upper` at once."""
        if lower is None or upper is None:
            return True
        return lower[0] < upper[0] or lower[0] == upper[0] and lower[1] and upper[1]


class PlatformMatch(BaseModel):
    """The platforms a rule holds for: every one that has the values it sets."""

    model_config = ConfigDict(extra="forbid")

    vendor: Vendor | None = None
    os: OS | None = None
    #: The versions of `os` the rule holds for, a range in the OS's own notation: `>=9.3(1), <10.2.1`.
    version: str | None = None
    model: str | None = None

    _range: VersionRange | None = PrivateAttr(None)

    @model_validator(mode="after")
    def _version_of_an_os(self):
        if self.version is not None:
            if self.os is None:
                raise ValueError("a version is of an OS, so a rule with a version names its os")
            self._range = VersionRange(self.os, self.version)
        return self

    @property
    def range(self) -> VersionRange | None:
        return self._range

    @property
    def rank(self) -> tuple[bool, bool, bool, bool]:
        """How specific the rule is: a model first, then an OS version, an OS, a vendor; none last."""
        return self.model is not None, self.version is not None, self.os is not None, self.vendor is not None

    def same_platforms(self, other: "PlatformMatch") -> bool:
        """Whether both rules can hold for a node at the same rank: alike, with ranges that overlap if any."""
        if self.model_dump(exclude={"version"}) != other.model_dump(exclude={"version"}):
            return False
        if (self.range is None) != (other.range is None):
            return False
        return self.range is None or self.range.overlaps(other.range)

    def vendor_of(self) -> Vendor | None:
        """The vendor of the platforms the rule holds for; None for a rule of every vendor."""
        device = device_types.get(self.model) if self.model else None
        if self.vendor or device:
            return self.vendor or device.vendor
        return self.vendor_of_os(self.os) if self.os else None

    @staticmethod
    def vendor_of_os(os: OS) -> Vendor:
        """Every OS is named after its vendor: `cisco_ios`."""
        return Vendor(os.value.split("_")[0])

    def covers(self, platform: NodePlatform) -> bool:
        if self.range is not None and not self.range.holds(platform.os_version):
            return False
        return all(
            wanted is None or wanted == have
            for wanted, have in (
                (self.vendor, platform.vendor),
                (self.os, platform.os),
                (self.model, platform.model),
            )
        )


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match: PlatformMatch = PlatformMatch()
    #: What the read value is multiplied by, to the metric's unit: `0.01` for hundredths, `1024` for kilobytes.
    scale: float | None = None
    #: For a state: the device's value of each of the catalog's states, by the state's name.
    states: dict[int, str] = {}

    @property
    def decimals(self) -> int | None:
        """A scale that is a power of ten below one as the number of decimal places the value is moved, `0.01` → 2,
        which telegraf applies as it reads; None for any other scale, which a processor applies."""
        if self.scale is None or not 0 < self.scale < 1:
            return None
        places = round(-math.log10(self.scale))
        return places if math.isclose(self.scale, 10.0**-places) else None


class IcmpBinding(Binding):
    """A field of telegraf's ping input. Pinging is the same everywhere, so these rules have no `match`."""

    field: str


class SnmpBinding(Binding):
    #: A label read from a row's index rather than from a column, for a table whose index is not readable.
    INDEX: ClassVar[str] = "index"

    #: A scalar's OID with its instance (`.0`), or a column of `table`.
    oid: str = Field(pattern=NUMERIC_OID)
    #: The table a column belongs to: the columns of one table are walked together, a row per index.
    table: str | None = Field(None, pattern=NUMERIC_OID)
    #: Other tables indexed as `table` is, whose columns join its rows: ifXTable and the EtherLike-MIB's
    #: dot3StatsTable are indexed by ifIndex as ifTable is, so a row of each is the same interface.
    joined: list[Annotated[str, Field(pattern=NUMERIC_OID)]] = []
    #: For a column: the column that gives each label, `interface` from `ifDescr`, or `index`, the row's index.
    labels: dict[str, str] = {}
    #: For a column: only the rows whose column has one of the values, by the column. Of a table that holds more
    #: than the metric is of, the rows it is of: the power supplies of a table of every component.
    where: dict[Annotated[str, Field(pattern=NUMERIC_OID)], list[int | str]] = {}

    @model_validator(mode="after")
    def _columns_of_the_table(self):
        if (self.labels or self.where or self.joined) and self.table is None:
            raise ValueError("labels, where and joined are of a table's rows, so the binding names its table")
        if list(self.labels.values()).count(self.INDEX) > 1:
            raise ValueError("a row has one index, so one label at most is read from it")
        tables = [self.table, *self.joined]
        columns = [self.oid, *(oid for oid in self.labels.values() if oid != self.INDEX), *self.where]
        for oid in columns if self.table else []:
            if not any(oid.startswith(f"{table}.") for table in tables):
                raise ValueError(f"{oid} is not a column of the table {self.table} or of one joined to it")
        if any(not values for values in self.where.values()):
            raise ValueError("a column of `where` keeps the rows with one of its values, so it names one at least")
        return self


class MdtBinding(Binding):
    #: The path subscribed to, from its root.
    path: str = Field(pattern=r"^/")
    #: The key of the path that gives each label, `interface` from `name`.
    labels: dict[str, str] = {}


class MetricBindings(BaseModel):
    """The rules of one metric, per source."""

    model_config = ConfigDict(extra="forbid")

    icmp: list[IcmpBinding] = []
    snmp: list[SnmpBinding] = []
    mdt: list[MdtBinding] = []

    def of(self, source: MetricSource) -> list[Binding]:
        return getattr(self, source.value)


class BindingCatalog:
    """The bindings of every metric, read from the YAML files and checked against the metric catalog when built."""

    PACKAGE_DIRECTORY = "bindings"

    def __init__(self, bindings: dict[str, MetricBindings] | None = None, metrics: MetricCatalog | None = None):
        self.metrics = metrics or MetricCatalog()
        self._by_metric = self.read_package() if bindings is None else bindings
        problems = [problem for name, found in self._by_metric.items() for problem in self.problems_of(name, found)]
        if problems:
            raise ValueError("the metric bindings are wrong:\n" + "\n".join(f"- {p}" for p in problems))

    def __iter__(self) -> Iterator[tuple[str, MetricBindings]]:
        return iter(self._by_metric.items())

    @classmethod
    def read_package(cls) -> dict[str, MetricBindings]:
        directory = resources.files("acex_devkit.metrics").joinpath(cls.PACKAGE_DIRECTORY)
        return cls.read_files(sorted(Path(str(directory)).glob("*.yaml")))

    @classmethod
    def read_files(cls, paths: Iterable[Path]) -> dict[str, MetricBindings]:
        """The bindings of the files, one per domain: `system.yaml` holds the metrics `system.*`."""
        found: dict[str, MetricBindings] = {}
        for path in paths:
            for name, rules in (yaml.safe_load(path.read_text()) or {}).items():
                if not name.startswith(f"{path.stem}."):
                    raise ValueError(f"{path.name} binds {name}, which is not of the domain {path.stem}")
                try:
                    found[name] = MetricBindings.model_validate(rules)
                except ValidationError as error:
                    raise ValueError(f"{path.name}: {name}: {error}") from None
        return found

    def get(self, metric: str) -> MetricBindings | None:
        return self._by_metric.get(metric)

    def binding(self, metric: str, source: MetricSource, platform: NodePlatform) -> Binding | None:
        """The rule for a metric from a source on a platform: the most specific of those that hold for it."""
        found = self._by_metric.get(metric)
        rules = [rule for rule in found.of(source) if rule.match.covers(platform)] if found else []
        return max(rules, key=lambda rule: rule.match.rank, default=None)

    def coverage(self, by: type[Vendor] | type[OS] = Vendor) -> dict[str, dict[Vendor | OS, list[MetricSource]]]:
        """Per metric that is read from devices, and per vendor or per OS: the sources with a rule that can hold for
        it. A rule for a model counts for its vendor and each OS of it; a rule for an OS or its versions for the OS."""
        report: dict[str, dict[Vendor | OS, list[MetricSource]]] = {}
        for definition in self.metrics:
            if not definition.bound:
                continue
            found = self._by_metric.get(definition.name) or MetricBindings()
            report[definition.name] = {
                column: [source for source in MetricSource if self._reaches(found.of(source), column)] for column in by
            }
        return report

    def coverage_table(self, by: type[Vendor] | type[OS] = Vendor) -> str:
        """The coverage as a text table: metrics down, vendors or OSes across, the sources in each cell."""
        columns = list(by)
        rows = [["metric", *columns]]
        rows += [[name, *(",".join(cells[c]) or "-" for c in columns)] for name, cells in self.coverage(by).items()]
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
        lines = ["  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)) for row in rows]
        return "\n".join(line.rstrip() for line in lines)

    def problems_of(self, name: str, found: MetricBindings) -> list[str]:
        definition = self.metrics.get(name)
        if definition is None:
            return [f"{name} is not a metric of the catalog"]
        if definition.derivation is not None:
            return [f"{name} is derived by the server, so nothing collects it"]
        if definition.summary_of:
            return [f"{name} is summed up by the telemetry agents, so nothing binds it"]
        problems: list[str] = []
        for source in MetricSource:
            rules = found.of(source)
            problems += [
                f"{name} ({source}): {problem}" for rule in rules for problem in self._problems(definition, rule)
            ]
            matches = [rule.match for rule in rules]
            problems += [
                f"{name} ({source}) has two rules for {match.model_dump(exclude_none=True) or 'every platform'}"
                for i, match in enumerate(matches)
                if any(match.same_platforms(before) for before in matches[:i])
            ]
        return problems

    def _problems(self, definition: MetricDefinition, rule: Binding) -> list[str]:
        problems: list[str] = []
        own = [label for label in self.metrics.stored_labels_of(definition) if label not in COMMON_LABELS]
        given = set(getattr(rule, "labels", {}))
        problems += [f"has no label {label!r}" for label in sorted(given - set(own))]
        if not isinstance(rule, IcmpBinding):
            problems += [f"does not say which column or key gives {label!r}" for label in own if label not in given]
        elif own:
            problems.append(f"ping has no {', '.join(own)}")
        if rule.match.model and device_types.get(rule.match.model) is None:
            problems.append(f"{rule.match.model!r} is not a declared device type")
        if rule.scale is not None:
            if definition.kind is MetricKind.state:
                problems.append("a state is not scaled")
            elif rule.scale <= 0:
                problems.append(f"the scale {rule.scale} is not above zero")
        if rule.states and definition.kind is not MetricKind.state:
            problems.append(f"has states but {definition.name} is a {definition.kind}")
        problems += [
            f"{state!r} is not a state of {definition.name}"
            for state in rule.states.values()
            if state not in definition.states.values()
        ]
        return problems

    @staticmethod
    def _reaches(rules: list[Binding], column: Vendor | OS) -> bool:
        if isinstance(column, OS):
            vendor = PlatformMatch.vendor_of_os(column)
            return any(rule.match.os in (None, column) and rule.match.vendor_of() in (None, vendor) for rule in rules)
        return any(rule.match.vendor_of() in (None, column) for rule in rules)
