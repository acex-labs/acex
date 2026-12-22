# Metrics query API

Reading metrics, the time series ACEX's telemetry collects, through ACEX's own API instead of InfluxDB's, and the
operational state drivers collect through an API of its own. Steps 1 to 7 are built on `feat/metrics-api`; what is
left is under [Not yet](#not-yet). It builds on [availability zones](availability-zones.md): every node has at most one
region and one zone.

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
| | `memory_utilization` | percent | gauge | |
| hardware | `fan_status`, `psu_status` | | state | `component` |
| interface | `in_octets`, `out_octets` | bytes | counter | interface |
| | `in_` / `out_unicast_packets`, `_multicast_packets`, `_broadcast_packets` | packets | counter | |
| | `in_discards`, `out_discards`, `in_unknown_protocols` | packets | counter | |
| | `in_errors`, `out_errors`, `fcs_errors`, `alignment_errors`, `symbol_errors`, `frame_too_long`, `late_collisions` | errors | counter | |
| | `speed` | Mbit/s | gauge | |
| | `oper_status`, `admin_status` | | state | |
| | `in_utilization`, `out_utilization` | percent | derived: `rate(octets) × 8 / speed` | |
| health | `unreachable` | | gauge, 0 or 1 | |
| | `interfaces_down`, `interfaces_discarding`, `interfaces_erroring`, `interfaces_hot`, `interfaces_flapping` | interfaces | gauge | |
| | `components_not_ok` | components | gauge | |

39 metrics. CPUs and memory pools are listed one by one; a query without `group_by` folds them to the node's mean.

States:

- `oper_status`: IF-MIB's `1 up, 2 down, 3 testing, 4 unknown, 5 dormant, 6 not_present, 7 lower_layer_down`;
  `admin_status`: `1 up, 2 down, 3 testing`.
- `fan_status`, `psu_status`: ordered by severity, so `max` over several components is the worst of them:
  `0 not_present, 1 ok, 2 unknown, 3 warning, 4 critical, 5 failed`. Each vendor's values are mapped to these in the
  binding (Cisco `normal` → `ok`, `shutdown` → `failed`; Juniper `running` → `ok`, `down` → `failed`).

A node's health (`health.*`) is summed up by the telemetry agent that collects the node, from the metrics it reads
(`summary_of` in the definition): the number of its interfaces or components in a bad state now, and whether it answered
no ping. Nothing binds these. Above a node, a place counts its nodes by them, `sum` over the nodes of a site is the
nodes down or the interfaces discarding, so that neither a dashboard nor a client reads every interface of the network
to know where something is wrong.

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
system.uptime:
  snmp:
    - oid: 1.3.6.1.2.1.1.3.0          # SNMPv2-MIB::sysUpTime, any vendor
      scale: 0.01                     # TimeTicks are hundredths of a second

interface.in_octets:
  snmp:
    - table: 1.3.6.1.2.1.31.1.1       # IF-MIB::ifXTable
      oid: 1.3.6.1.2.1.31.1.1.1.6     # IF-MIB::ifHCInOctets
      labels: {interface: 1.3.6.1.2.1.31.1.1.1.1}   # IF-MIB::ifName

hardware.fan_status:
  snmp:
    - match: {vendor: cisco}
      table: 1.3.6.1.4.1.9.9.13.1.4   # CISCO-ENVMON-MIB::ciscoEnvMonFanStatusTable
      oid: 1.3.6.1.4.1.9.9.13.1.4.1.3
      labels: {component: 1.3.6.1.4.1.9.9.13.1.4.1.2}
      states: {1: ok, 2: warning, 3: critical, 4: failed, 5: not_present}
```

Sources are `icmp` (a field of telegraf's ping input), `snmp` (a scalar, or a column of a table) and `mdt` (a path
and the keys that give labels). The shipped bindings read reachability (ping), `system.uptime` and every interface
metric (IF-MIB and EtherLike-MIB, any vendor); CPU, memory, fans and power supplies for Cisco (NX-OS from
CISCO-PROCESS-MIB and CISCO-ENTITY-FRU-CONTROL-MIB, as it has neither CISCO-MEMORY-POOL-MIB nor CISCO-ENVMON-MIB);
and CPU per processor for FortiGate. The interface columns of ifTable, ifXTable and dot3StatsTable, all indexed by
ifIndex, are one table (`joined`), each row named by `ifDescr`, the full name the drivers read back to a port;
a FortiGate leaves `ifDescr` empty, so its rows are named by `ifName` (`wan`, `lan1`).

- `match` takes `vendor`, `os`, `version` and `model`; the most specific rule wins (model, OS version, OS, vendor,
  none). Values are checked against devkit's `Vendor` and `OS` and the `DeviceType` registry. `version` is a range in
  the OS's own notation (`>=9.3(1), <10.2.1`), compared by the OS's version scheme, for releases that answer otherwise
  than the rest of their OS; two ranges of one OS may not overlap. A node whose version is unknown, or a cluster whose
  members run different versions, gets the OS's rule.
- OIDs are numeric, with the MIB name as a comment, so telegraf needs no MIB files.
- A binding also says which column or key gives each label (`interface` from `ifDescr`), or `index` for a table whose
  index is not readable (telegraf's `index_as_tag`, renamed per node); which rows of its table it is of (`where`: the
  power supplies of a table of every powered component, kept as they are read); how to scale the value to the
  metric's unit (`0.01`, applied by telegraf as `conversion = "float(n)"`, or `1024`, by a scale processor); and how
  to map a vendor's states (an enum processor). A gauge is always written as a float, so that one vendor's integer and
  another's scaled value are one type in InfluxDB. Processors are narrowed to the nodes of the binding by `tagpass` on
  `node_id` alone: telegraf passes a metric that matches any one key of a tagpass.
- Tests check that every binding names a metric of the catalog, a valid OID and known match values. A coverage report
  (metric × vendor, or × OS: `python -m acex_devkit.metrics os`) shows what is missing.

**One source per node and metric.** When the telegraf config is rendered, a `SourceResolver` picks MDT when the
agent may collect MDT and a binding exists for the platform, and SNMP otherwise. Nothing is collected twice, and
reading never merges sources. A counter that restarts when a node changes source is handled by `rate`.

Telemetry components are one per node and source (SNMP: per node and domain, one input per measurement), rendered
from the bindings with the processors that normalize names and states. Processors alike are rendered once per agent.
Every value is tagged with `telemetry_agent` (`[global_tags]`) and `source`. A node whose platform has no binding for
a source is reported in the coverage as `no_binding`.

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

The catalog says of each metric whether it is `collected` now: some telemetry agent collects it for some node (for a
summed up or derived metric, what it comes from). A client shows nothing of a metric that is not.

Without an InfluxDB 3 the query endpoints answer 503 with `{"code": "not_configured"}`, and when the store does not
answer, 502 with `{"code": "unavailable"}`; in a batch each failed query has `error_code`: `invalid`, `unavailable` or
`failed`. A client shows no metrics at all for the first, what it last had for the second.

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
    error_code: str | None = None      # invalid, unavailable or failed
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

1. Devkit models (`acex_devkit/models/metrics.py`) and the catalog. **Done.**
2. Binding catalog (YAML), its validation and coverage report (`python -m acex_devkit.metrics`); `SourceResolver`.
   **Done.**
3. Telemetry components per node and source; `ping` and `snmp` to the canonical schema; Grafana dashboards follow.
   **Done.**
4. `InterfaceNaming` in devkit (`port_naming_class` on the driver, `interface_naming(node)`) and the drivers that have
   a naming class. **Done.**
5. `MetricStore` and `InfluxV3MetricStore`. **Done**: the SQL was run against DataFusion, InfluxDB 3's engine, and
   against an InfluxDB 3 Core 3.12 server with known data.
6. `MetricsService` and the router. **Done.**
7. Client, CLI and MCP. **Done.**

Collecting interface, system and hardware metrics is a feature of its own, running alongside: it adds their bindings
to the catalog once steps 1 to 3 are in.

### Not yet

- **MDT is not rendered.** The bindings and the resolver know MDT, but no binding has a path yet and no telegraf
  input renders one; the resolver is given the sources that render (`icmp`, `snmp`). The first MDT binding brings its
  input (gNMI) and passes the agent's capabilities to the resolver.
- **Coverage per node and metric.** The agent's coverage is still per node and capability.
- **The device scope.** The service takes the nodes a caller may see and narrows every query to them; the routes pass
  none until device-scoped permissions are built.
- **Old data.** Values written as `ping` and `snmp` before the change stay there; nothing moves them.

## Out of scope

- CPU, memory and hardware of other vendors: each needs its vendor's MIB as rules in the bindings. FortiOS gives its
  memory only as a share and has no table of fans and power supplies apart from its other sensors.
- Anomaly detection; clients can do it from statistics and baselines.
- Retention and downsampling in Influx.
- Fewer, larger telegraf inputs: the config stays one input per node for now.

## Operational state: `/oper`

What drivers collect (facts, neighbours, later interface tables and routes) is kept apart from metrics: the latest
snapshot per node and kind, replaced when the node is read again, with the same identities as metrics (`node_id`, an
interface by name and identity), so a port is the same port in both.

| Endpoint | |
|---|---|
| `GET /oper` | the kinds |
| `GET /oper/{kind}?node_id=&site=&region=&availability_zone=` | the snapshots of a kind; places by exact name |
| `GET /oper/{kind}/{node_id}` | one node's snapshot; 404 when there is none |
| `POST /oper/snapshots` | a collector's snapshot of one kind for one node (`{kind, node_id, data}`) |

Permissions `oper.read` and `oper.report`. Two kinds put the pattern in place:

- `facts` (`DeviceFacts`), kept in the table `oper_snapshot` (one row per node and kind, the JSON of the model, a hash
  to tell whether it changed). The collection agent sends it after the configuration. A new kind of this sort is a
  model, an `OperKind` and a `SnapshotTable` subclass.
- `lldp_neighbors`, kept in the table the topology reads, each local port also by its identity. The old
  `/operations/lldp_neighbors` routes stay for the agents and clients that use them.

Numbers from operational state may later be written as metrics with `source=collection`, which the `SourceResolver`
ranks below telemetry.
