# Agents

ACE-X uses three long-running agents to bridge the backend to the outside world. Each agent polls the backend on a configurable interval, compares desired state to actual state, and reconciles.

## Collection Agent

**Purpose:** Pull running configs from network devices and upload them to ACE-X.

```mermaid
sequenceDiagram
    autonumber
    participant CA as Collection Agent
    participant BE as Backend API
    participant DEV as Network Device

    loop Every 60 seconds or when the manifest revision changes
        CA->>BE: Request manifest
        activate BE
        BE-->>CA: Return targets, credential IDs, and revision
        deactivate BE

        Note over CA,BE: Collect the configuration for each assigned target
        CA->>BE: Request decrypted credentials
        activate BE
        BE-->>CA: Return credentials
        deactivate BE

        CA->>DEV: Connect via SSH and request running configuration
        activate DEV
        DEV-->>CA: Return raw configuration
        deactivate DEV

        CA->>BE: Submit parsed observed configuration
        activate BE
        BE-->>CA: Confirm configuration received
        deactivate BE

        Note over CA,DEV: Discover the device's direct neighbors
        CA->>DEV: Request LLDP/CDP neighbor data
        activate DEV
        DEV-->>CA: Return neighbor data
        deactivate DEV

        CA->>BE: Submit discovered topology neighbors
        activate BE
        BE-->>CA: Confirm topology received
        deactivate BE

        CA->>BE: Acknowledge manifest revision
    end
```

The collection agent:

- Fetches a manifest from the backend listing which nodes to collect
- Re-triggers a collection cycle when `config_revision` changes (new nodes added, parameters changed)
- Collects every `interval_seconds` otherwise, 21600 (6 hours) by default. The interval is set per agent under
  Settings > Collection agents, and saving an agent starts a cycle within a minute
- Reads each node's configuration, LLDP/CDP neighbours and facts (vendor, OS and its version, model, serial number).
  The backend copies the reported OS version onto the node's asset, which software compliance and the CVE check read;
  the asset's OS, model and serial number are not changed, and a cluster's members are skipped
- Uses up to 20 concurrent SSH connections
- Downloads and installs missing NED drivers from the backend via pip before every collection
  cycle — no driver is baked into the agent image, so a NED added or upgraded on the backend is
  picked up without rebuilding or restarting the agent (an upgrade of a driver the process has
  already imported is the exception and is logged as needing a restart)
- Does not install a driver that declares a NED interface it cannot run. If it already has a driver
  for that NED it keeps using it and logs the reason; if it has none, the nodes that need the NED report
  the reason and are tried again every five minutes
  (see [Drivers](drivers.md#keeping-a-driver-and-the-process-that-runs-it-in-step))
- Parses the raw config through the NED driver's parser before uploading — the backend stores the structured `ComposedConfiguration`, not raw text

### Configuration

```bash
ACEX_API_URL=http://backend:8080
ACEX_AGENT_ID=<collection-agent-uuid>
ACEX_CLIENT_ID=collection-agent
ACEX_CLIENT_SECRET=...
ACEX_ISSUER_URL=http://keycloak:8180/realms/acex
```

## Telemetry Agent

**Purpose:** Keep a Telegraf configuration file in sync with ACE-X's desired observability state.

```mermaid
flowchart LR
    BE["Backend API"] -->|"renders config"| TA["Telemetry Agent"]
    TA -->|"writes telegraf.conf"| TG["Telegraf"]
    TG -->|"polls via SNMP"| DEV["Network Devices"]
    DEV -->|"returns metrics"| TG
    TG -->|"stores metrics"| IDB[("InfluxDB")]

    classDef service fill:#eef2ff,stroke:#818cf8,color:#1e1b4b
    classDef agent fill:#f0fdfa,stroke:#2dd4bf,color:#134e4a
    classDef device fill:#fff7ed,stroke:#fb923c,color:#7c2d12
    classDef database fill:#f5f3ff,stroke:#a78bfa,color:#4c1d95

    class BE service
    class TA,TG agent
    class DEV device
    class IDB database
```

The telemetry agent:

- Polls the backend every 60 seconds for its agent object
- Re-writes `telegraf.conf` when `config_revision` changes
- Does not run Telegraf itself — Telegraf is a co-located binary that reads the config file independently
- ACE-X generates the full Telegraf config from: SNMP input blocks (one per monitored node), ICMP inputs, syslog/trap inputs, and InfluxDB output blocks

### Configuration

```bash
ACEX_API_URL=http://backend:8080
ACEX_AGENT_ID=<telemetry-agent-uuid>
ACEX_CLIENT_ID=telemetry-agent
ACEX_CLIENT_SECRET=...
ACEX_ISSUER_URL=http://keycloak:8180/realms/acex
TELEGRAF_CONFIG_PATH=/etc/telegraf/telegraf.conf
```

## Grafana Sync

**Purpose:** Keep a Grafana instance in sync with ACE-X-generated dashboards and datasources.

```mermaid
sequenceDiagram
    participant GS as Grafana Sync
    participant BE as Backend API
    participant GF as Grafana

    loop Every 60 s
        GS->>BE: GET /observability/grafana/datasources
        GS->>BE: GET /observability/grafana/dashboards
        Note over GS: Compute SHA-256 of desired state
        alt Desired state changed or last apply failed
            GS->>GF: Ensure managed folder exists
            GS->>GF: Create/update datasources
            GS->>GF: Upsert dashboards
            GS->>GF: Delete orphaned dashboards (if prune=true)
        end
    end
```

The grafana-sync agent:

- Detects changes via a SHA-256 digest of the full desired state — avoids unnecessary API calls
- Only manages dashboards in its own folder — never touches user-created dashboards in other folders
- Retries on the next cycle if an apply fails

### The dashboards

ACEX generates the dashboards for any network, from a handful of nodes to many thousands, without knowing its shape
beforehand. They are levels the network is looked at from, each a summary of the level under it, and perspectives
across them:

| Dashboard | UID | Answers |
|---|---|---|
| Network overview | `acex-global` | Is anything wrong, and where, and is it getting better? Coverage (the share of the inventory measured, configurations collected), nodes down, with drops, errors, full or flapping links, hardware faults, restarted; compliance, exposure to CVEs and changes; the direction of each over a week or a day; a row per region (per site without regions) |
| Region overview | `acex-region` | Is it the region or one site of it? The same per availability zone and site. Offered when some node has a region |
| Site overview | `acex-site` | Which node? A row per node, per role, the nodes of the inventory that nothing measures, reachability (the worst nodes of a large site), and changes |
| Node details | `acex-node` | What is wrong with it? Reachability per probe, system, hardware, a row per interface, the top interfaces, compliance and changes |
| Interface details | `acex-interface` | What happens on the link? Traffic, utilization, packets, errors, discards and state. Offered when interfaces are collected |
| Changes and compliance | `acex-changes-compliance` | How compliant the network is and is becoming, the versions it runs, and how much changes outside the intent flow, where |
| Telemetry collection | `acex-collection` | Does the telemetry arrive? The nodes each agent collects now beside the last day, and the nodes that went silent |

Flags go up and comparisons stay down. Above a node, a dashboard counts the nodes in a bad state per place, from the
summary each telemetry agent writes per node (`health`: interfaces down, discarding, erroring, above 80 % of their speed, flapping; components not ok), and
never compares interfaces across the network; interfaces are ranked only on a node's dashboard. A table row links to
the level under it, keeping the range and the places chosen, and every dashboard links to the others at the top.

A panel appears only when what it reads is written: a metric that some telemetry agent collects (granted the
capability, for a node with a binding of the metric), or what ACEX writes itself to its InfluxDB 3: the compliance of each node
(`compliance`, the counts ACEX's compliance pages sum, so that a percentage is the same in both), written each time the
installation is measured (every ten minutes) and when a node's configuration changes; and each change of configuration
(`config_change`), with its `source`: `apply` when a patch applied by a job made it (with the job and who ordered it),
`shadow` for any other, found by the collection or by an apply's first read, which uploads saying why it read.
ACEX also writes its inventory every hour (`inventory`: each node, and how long ago its
configuration was collected), so that what is not measured shows, and each node's exposure to CVEs (`cve`: the
unresolved CVEs affecting it by severity, and those not triaged). Changes are drawn over the time series of every dashboard of a place.

The dashboards read InfluxDB 3 with SQL: the generated datasource uses the InfluxDB datasource's SQL mode (Flight SQL),
with the token of the backend's InfluxDB settings. InfluxDB 3 Core reads at most 432 Parquet files in one query, which
is about three days of what is written every minute and a week of what is written every hour; the dashboards' default
ranges stay within that. For longer ranges, raise the server's `--query-file-limit` or use InfluxDB 3 Enterprise, which
compacts its files. A level the network is not modelled
with is skipped, and a dashboard with nothing to show, or with no InfluxDB 3 to read, is not listed by `GET /api/v1/observability/grafana/dashboards`,
not put into Grafana and, if it was, removed from the folder at the next sync.

Telemetry is written in the canonical schema of the [metrics API](../design/metrics-api.md): the measurement is the metric's domain and the field the rest of its name. Ping writes `latency`, `jitter` and `packet_loss` to `reachability`; SNMP writes `uptime` (`sysUpTime`, in seconds) to `system`. Every value has the tags `node`, `node_id`, `site`, `availability_zone` and `region` where the node has them, `source` (`icmp`, `snmp`) and `telemetry_agent`, the agent that collected it. What is read from which OID on which platform is declared in devkit's metric bindings. Samples written before as `ping` and `snmp` (and, before that, in one measurement per node name) stay where they are.

Each agent also sums up the health of each node it collects, once per period (60 s), in telegraf itself: an
`[[aggregators.starlark]]` in its configuration writes one row per node to `health` (tags as the node's, `source=summary`)
with the `health.*` metrics of the catalog: `unreachable` (no answer to the last pings), and the interfaces down (enabled
but not up), discarding, erroring (a counter that grew since the period before), above 80 % of their speed in or out,
and flapping (oper status changed), and the components not ok (fans and power supplies worse than ok, after the
agent's mapping to the catalog's states). A flag is written only when what it is summed up from was collected for the
node in the period, so a node that is only pinged has `unreachable` and no interface flag that would read as all well.
The first period after a start has no counters to compare with, so it raises no discarding, erroring or full link. The
levels above a node read these rows, one per node, never the interfaces themselves; the work is spread over the agents.

### Configuration

```bash
ACEX_API_URL=http://backend:8080
ACEX_CLIENT_ID=grafana-sync
ACEX_CLIENT_SECRET=...
ACEX_ISSUER_URL=http://keycloak:8180/realms/acex
GRAFANA_URL=http://grafana:3000
GRAFANA_TOKEN=...
```
