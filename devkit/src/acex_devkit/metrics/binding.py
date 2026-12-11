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
for its model, then its OS, then its vendor. Collecting writes what a binding reads under the metric's own name, so
reading needs to know neither the source nor the vendor.
"""

import math
from collections.abc import Iterable, Iterator
from enum import StrEnum
from importlib import resources
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from acex_devkit import device_types
from acex_devkit.metrics.catalog import COMMON_LABELS, MetricCatalog
from acex_devkit.models.metrics import MetricDefinition, MetricKind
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
    model: str | None = None


class PlatformMatch(BaseModel):
    """The platforms a rule holds for: every one that has the values it sets."""

    model_config = ConfigDict(extra="forbid")

    vendor: Vendor | None = None
    os: OS | None = None
    model: str | None = None

    @property
    def rank(self) -> int:
        """How specific the rule is: a model before an OS, an OS before a vendor, a vendor before none."""
        return 3 if self.model else 2 if self.os else 1 if self.vendor else 0

    def vendor_of(self) -> Vendor | None:
        """The vendor of the platforms the rule holds for; None for a rule of every vendor."""
        device = device_types.get(self.model) if self.model else None
        if self.vendor or device:
            return self.vendor or device.vendor
        # Every OS is named after its vendor: `cisco_ios`.
        return Vendor(self.os.value.split("_")[0]) if self.os else None

    def covers(self, platform: NodePlatform) -> bool:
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
    #: What the read value is multiplied by: a power of ten below one, which telegraf applies as it reads.
    scale: float | None = None
    #: For a state: the device's value of each of the catalog's states, by the state's name.
    states: dict[int, str] = {}

    @property
    def decimals(self) -> int | None:
        """The scale as the number of decimal places the value is moved, `0.01` → 2."""
        return round(-math.log10(self.scale)) if self.scale else None


class IcmpBinding(Binding):
    """A field of telegraf's ping input. Pinging is the same everywhere, so these rules have no `match`."""

    field: str


class SnmpBinding(Binding):
    #: A scalar's OID with its instance (`.0`), or a column of `table`.
    oid: str = Field(pattern=NUMERIC_OID)
    #: The table a column belongs to: the columns of one table are walked together, a row per index.
    table: str | None = Field(None, pattern=NUMERIC_OID)
    #: Other tables indexed as `table` is, whose columns join its rows: ifXTable and the EtherLike-MIB's
    #: dot3StatsTable are indexed by ifIndex as ifTable is, so a row of each is the same interface.
    joined: list[Annotated[str, Field(pattern=NUMERIC_OID)]] = []
    #: For a column: the column that gives each label, `interface` from `ifDescr`.
    labels: dict[str, str] = {}

    @model_validator(mode="after")
    def _columns_of_the_table(self):
        if self.labels and self.table is None:
            raise ValueError("labels are read from columns, so a binding with labels names its table")
        if self.joined and self.table is None:
            raise ValueError("only a column's table can be joined by others")
        tables = [self.table, *self.joined]
        for oid in [self.oid, *self.labels.values()] if self.table else []:
            if not any(oid.startswith(f"{table}.") for table in tables):
                raise ValueError(f"{oid} is not a column of the table {self.table} or of one joined to it")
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

    def coverage(self) -> dict[str, dict[Vendor, list[MetricSource]]]:
        """Per metric that is read from devices, and per vendor: the sources with a rule that can hold for it.
        A rule for a model or OS counts for its vendor."""
        report: dict[str, dict[Vendor, list[MetricSource]]] = {}
        for definition in self.metrics:
            if not definition.bound:
                continue
            found = self._by_metric.get(definition.name) or MetricBindings()
            report[definition.name] = {
                vendor: [source for source in MetricSource if self._reaches(found.of(source), vendor)]
                for vendor in Vendor
            }
        return report

    def coverage_table(self) -> str:
        """The coverage as a text table: metrics down, vendors across, the sources in each cell."""
        vendors = list(Vendor)
        rows = [["metric", *vendors]]
        rows += [
            [name, *(",".join(by_vendor[v]) or "-" for v in vendors)] for name, by_vendor in self.coverage().items()
        ]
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
                if match in matches[:i]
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
            elif not 0 < rule.scale < 1 or not math.isclose(rule.scale, 10.0**-rule.decimals):
                problems.append(f"the scale {rule.scale} is not a power of ten below one")
        if rule.states and definition.kind is not MetricKind.state:
            problems.append(f"has states but {definition.name} is a {definition.kind}")
        problems += [
            f"{state!r} is not a state of {definition.name}"
            for state in rule.states.values()
            if state not in definition.states.values()
        ]
        return problems

    @staticmethod
    def _reaches(rules: list[Binding], vendor: Vendor) -> bool:
        return any(rule.match.vendor_of() in (None, vendor) for rule in rules)
