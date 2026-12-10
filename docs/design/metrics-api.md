# Metrics query API

Plan for reading metrics, the time series ACEX's telemetry collects, through ACEX's own API instead of InfluxDB's.
Nothing is implemented yet; this document is what the draft pull request is reviewed against. It builds on
[availability zones](availability-zones.md): every node has at most one region and one zone.

## Why

Time series live in InfluxDB, and only Grafana reads them. Grafana stays, for its own audience, but the frontend,
the CLI and the AI agent need the same data in ACEX's terms:

- graphs for monitoring in the frontend, without going through Grafana;
- bandwidth and link errors on the topology views;
- the status of sites and nodes on the maps;
- an AI agent that looks for trends and anomalies, where today it only has values of the moment.

## Decisions

- **Queries go through a catalog of metrics, never in Influx syntax.** There is no escape hatch to a raw
  measurement or field: what is not in the catalog cannot be asked for. That keeps Influx out of the clients and lets
  the server add the caller's device scope to every query.
- **Metric names are names of the domain**, not of a way to collect: `reachability.latency`, `interface.in_octets`.
- **Data is normalized when it is written.** Telegraf writes a canonical schema whatever the source and vendor, so
  reading needs no knowledge of either.
- **InfluxDB v3 only, read with SQL**, behind a `MetricStore` abstraction so that other stores can come.
- **The server does the heavy work**: aggregation, derived metrics, statistics, comparison with an earlier window.
  It values nothing: thresholds and colours are the clients' (no "status" in the API).
- **Only telemetry for now.** Values that drivers collect are not metrics yet (see Open).

## The catalog

A metric is defined once, without its source:

```python
class MetricKind(StrEnum):
    gauge = "gauge"
    counter = "counter"
    state = "state"            # a value from a fixed set, decoded by `states`

class MetricDefinition(BaseModel):
    name: str                  # "interface.in_octets"
    unit: str | None           # "bytes", "packets", "errors", "ms", "percent", "s", "Mbit/s"
    kind: MetricKind
    labels: list[str]          # beyond the ones every metric has
    interface: bool = False    # has the interface by name and by identity
    states: dict[int, str] = {}
    description: str
    derivation: Utilization | None = None
```

Every metric has the labels `node_id`, `node`, `site`, `availability_zone`, `region` and `telemetry_agent`, the
agent that collected the value. Two agents measuring one node give two series: that is what probes from several
places are for. Keeping two agents from collecting the same node otherwise is for later.

A derived metric is computed by the server from others; clients cannot send expressions. `node_id`, `stack_index`,
`module_index` and `interface_index` are whole numbers: the catalog refuses other values and normalizes `05` to
`5`, since tags are text in the store.

### Metrics in v1

| Domain | Metric | Unit | Kind | Labels |
|---|---|---|---|---|
| reachability | `latency`, `jitter` | ms | gauge | |
| | `packet_loss` | percent | gauge | |
| system | `uptime` | s | gauge | |
| | `cpu_utilization` | percent | gauge | `cpu` |
| | `memory_used`, `memory_free` | bytes | gauge | `pool` |
| hardware | `fan_status`, `psu_status` | | state | `component` |
| interface | `in_octets`, `out_octets` | bytes | counter | interface |
| | `in_` / `out_unicast_packets`, `_multicast_packets`, `_broadcast_packets` | packets | counter | |
| | `in_discards`, `out_discards`, `in_unknown_protocols` | packets | counter | |
| | `in_errors`, `out_errors`, `fcs_errors`, `alignment_errors`, `symbol_errors`, `frame_too_long`, `late_collisions` | errors | counter | |
| | `speed` | Mbit/s | gauge | |
| | `oper_status`, `admin_status` | | state | |
| | `in_utilization`, `out_utilization` | percent | derived: `rate(octets) × 8 / speed` | |

32 metrics. CPUs and memory pools are listed one by one; a query without `group_by` folds them to the node's mean.

States:

- `oper_status`: IF-MIB's `1 up, 2 down, 3 testing, 4 unknown, 5 dormant, 6 not_present, 7 lower_layer_down`;
  `admin_status`: `1 up, 2 down, 3 testing`.
- `fan_status`, `psu_status`: ordered by severity, so `max` over several components is the worst of them:
  `0 not_present, 1 ok, 2 unknown, 3 warning, 4 critical, 5 failed`. Each vendor's values are mapped to these in the
  binding (Cisco `normal` → `ok`, `shutdown` → `failed`; Juniper `running` → `ok`, `down` → `failed`).

Later, each a feature of its own: temperature, optics (rx/tx power, laser bias, transceiver temperature), routing (BGP and OSPF
neighbours, prefixes), QoS per queue, and table sizes (MAC, ARP, routes, TCAM), which exist as values of the moment
today but are not kept as time series.

### Interfaces

ACEX knows an interface by its identity, `(type, stack_index, module_index, index)`; its name is derived by the
driver from the hardware (devkit's `DeviceType` has the layout, the driver's naming class the names). Influx stores
the name the device uses, as the driver renders it, in the tag `interface`. When reading, the service turns names
into identities through the node's driver, so that a port in metrics is the same port as in configuration, and
returns both:

```
interface=GigabitEthernet1/0/1, interface_type=ethernetCsmacd, stack_index=1, module_index=0, interface_index=0
```

A filter takes either. Devkit gets a contract for it on the driver facade, implemented in this feature for the drivers
that already have a naming class (cisco-ios, cisco-iosxe, cisco-smb, waystream); a driver without it gives names only.

```python
class InterfaceNaming(Protocol):
    def name(self, identity: InterfaceIdentity) -> str | None: ...
    def identity(self, name: str) -> InterfaceIdentity | None: ...
```

## Writing: the canonical schema

The schema is the contract between collecting and reading:

- measurement = the metric's domain (`interface`), field = the rest of its name (`in_octets`);
- tags = the catalog's labels, set when they have a value, plus `source` (`snmp`, `mdt`).

Vendor differences are solved where data is collected, by bindings, kept in one declarative catalog in devkit: one
YAML file per domain, organized per metric, so all vendors of one metric are seen together.

```yaml
system.cpu_utilization:
  snmp:
    - oid: 1.3.6.1.2.1.25.3.3.1.2           # HOST-RESOURCES-MIB::hrProcessorLoad, any vendor
    - match: {vendor: cisco}
      oid: 1.3.6.1.4.1.9.9.109.1.1.1.1.8    # CISCO-PROCESS-MIB::cpmCPUTotal5minRev
  mdt:
    - path: /openconfig-system:system/cpus/cpu/state/total/instant
```

- `match` takes `vendor`, `os` and `model`; the most specific rule wins (model, OS, vendor, none). Values are checked
  against devkit's `Vendor` and `OS` and the `DeviceType` registry.
- OIDs are numeric, with the MIB name as a comment, so telegraf needs no MIB files.
- A binding also says which column or key gives each label (`interface` from `ifName`, or `ifDescr` where a vendor
  puts the short name in `ifName`), how to scale the value and how to map a vendor's states.
- Tests check that every binding names a metric of the catalog, a valid OID and known match values. A coverage report
  (metric × vendor) shows what is missing.

**One source per node and metric.** When the telegraf config is rendered, a `SourceResolver` picks MDT when the
agent may collect MDT and a binding exists for the platform, and SNMP otherwise. Nothing is collected twice, and
reading never merges sources. A counter that restarts when a node changes source is handled by `rate`.

Telemetry components become one per node and source, rendered from the bindings with the processors that normalize
names, scale and states. Coverage, today per node and capability, becomes per node and metric.

The existing `ping` and `snmp` measurements move to the schema (`reachability`, `system`), and the generated Grafana
dashboards follow.

## Reading

### Endpoints

Under the observability router, next to Grafana:

| Endpoint | |
|---|---|
| `GET /observability/metrics` | the catalog |
| `GET /observability/metrics/labels/{label}/values?metric=&...` | values to filter on; the last 24 hours by default |
| `POST /observability/metrics/query` | a batch of queries, answered in the same order |

Permission: `observability.metrics.read`. A device scope on it (`@region:north`) becomes a filter on `node_id` in
every query.

### A query

```python
class MetricQuery(BaseModel):
    metric: str
    mode: Literal["range", "instant"] = "range"
    start: str = "-1h"                     # relative or ISO 8601; every query has a window
    end: str = "now"
    filter: dict[str, list[str]] = {}      # values of one label: any of them; several labels: all of them
    group_by: list[str] = []               # none: every matching series folded into one
    aggregate: Aggregate = "mean"          # within each series and step
    series_aggregate: Aggregate = "mean"   # across the series one group folds
    transform: Literal["rate", "increase"] | None = None   # required for a counter
    unit: Literal["bits"] | None = None    # a metric in bytes read as bits; stored values stay bytes
    step: str | None = None                # None: chosen from max_points
    max_points: int = 300
    order_by: Literal["value"] | None = None   # instant only: top N
    limit: int | None = None
    include: set[Literal["points", "stats"]] = {"points"}
    compare_offset: str | None = None      # e.g. "7d": the same window that long ago, for stats
```

- `Aggregate` is `mean`, `min`, `max`, `sum`, `count`, `last` or `p95`.
- **Two steps.** A query aggregates within each series first, then across series. "Total bandwidth in a region" is
  `aggregate: mean, series_aggregate: sum`; done in one step, a sum would add every sample of a step.
- **Instant** aggregates over the whole window: one value per series. `last` over `-5m` is "now"; with `order_by` and
  `limit`, "the ten busiest links".
- **Counters** are read as a `rate` (per second) or an `increase` (growth per step, or over the window). Their own
  value counts from when the device started, so a query of one without a transform is refused. Both are computed in
  SQL from the difference to the previous point of the series, a drop being a restart; the store reads one point
  before the window so the first step is whole.
- **Units**: the answer says its unit, following the transform (`bytes/s`) and `unit: bits` (`bits/s`). Prefixes
  such as Mbit/s are the client's to choose.
- Filters on `site`, `availability_zone` and `region` are equality on single-value tags.
- Guards: the step follows from `max_points`, and a cap on the number of series sets `truncated`.

### An answer

```python
class SeriesStats(BaseModel):
    count: int
    min: float
    max: float
    mean: float
    p95: float
    stddev: float
    slope: float                       # trend, in the unit per hour

class Series(BaseModel):
    labels: dict[str, str]
    timestamps: list[int] = []         # epoch milliseconds; columns scale better than pairs
    values: list[float | None] = []    # None: a gap
    value: float | None = None         # instant
    stats: SeriesStats | None = None
    baseline: SeriesStats | None = None    # with compare_offset
    deviation: float | None = None         # (mean - baseline.mean) / baseline.stddev

class MetricResult(BaseModel):
    metric: str
    unit: str | None
    step: str | None                   # the step used
    series: list[Series] = []
    truncated: bool = False
    error: str | None = None           # one query failing does not fail the batch
```

### In the backend

- `MetricCatalog`: the definitions, by name; checks labels and filters.
- `MetricStore`, abstract, and `InfluxV3MetricStore`: the canonical schema read with SQL (`date_bin` for steps, CTEs
  for the two steps). It reads through `InfluxDBSettings.primary_output`; without a v3 output the endpoints answer
  503.
- `MetricsService`: validation, the device scope, guards, the batch run in parallel, derived metrics, statistics,
  baseline and deviation, interface names and identities.

## Clients

- **Frontend** polls; there is no push.
- **Client and CLI**: `acex metrics list`, `acex metrics query reachability.latency site=HQ -r 1h --by node_id
  [--instant] [--stats]`.
- **MCP**: `list_metrics` and `query_metrics`, whose `detail` is `summary` (statistics only, the default), `series`
  (few points) or `full`, with `compare_offset`. An agent starts wide and goes into the series that stand out.

## Steps

1. Devkit models (`acex_devkit/models/metrics.py`) and the catalog.
2. Binding catalog (YAML), its validation and coverage report; `SourceResolver`.
3. Telemetry components per node and source; `ping` and `snmp` to the canonical schema; Grafana dashboards follow.
4. `InterfaceNaming` in devkit and the drivers that have a naming class.
5. `MetricStore` and `InfluxV3MetricStore`.
6. `MetricsService` and the router.
7. Client, CLI and MCP.

Collecting interface, system and hardware metrics is a feature of its own, running alongside: it adds their bindings
to the catalog once steps 1 to 3 are in.

## Out of scope

- Collecting interface, system and hardware metrics (the parallel feature).
- Anomaly detection; clients can do it from statistics and baselines.
- Retention and downsampling in Influx.
- Fewer, larger telegraf inputs: the config stays one input per node for now.

## Next to metrics

**Operational state that drivers collect** (interface tables, neighbours, routes) is kept apart from metrics: a
router of its own, `/oper`, with the latest snapshot per node and kind, in a feature of its own. It uses the same
identities (`node_id`, interface identity) as metrics, so a port is the same port in both. Numbers from it may later
be written as metrics with `source=collection`, which the `SourceResolver` ranks below telemetry.
