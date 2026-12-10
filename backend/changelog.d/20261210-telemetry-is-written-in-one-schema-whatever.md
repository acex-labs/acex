---
kind: changed
title: Telemetry is written in one schema whatever collects it
breaking: true
audience: admin
---
Ping results are written to the measurement `reachability` (fields `latency`, `jitter`, `packet_loss`) instead of
`ping`, and SNMP uptime to `system` (field `uptime`, in seconds) instead of `snmp` in hundredths of a second. Every
value carries the tags `source` and `telemetry_agent`, the agent that collected it. The generated Grafana dashboards
read the new measurements; dashboards of your own that read `ping` or `snmp` must be changed. Data written before the
change stays under the old names.
