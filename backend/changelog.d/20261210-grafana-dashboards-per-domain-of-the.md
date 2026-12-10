---
kind: changed
title: Grafana dashboards per domain of the metric catalog, of the metrics that are collected
breaking: true
audience: admin
---
The generated dashboards are now one per domain of the metric catalog: `acex-reachability`, `acex-system`,
`acex-hardware` and `acex-interfaces`, in place of `acex-icmp-overview` and `acex-snmp-overview`. A panel appears
when some telemetry agent collects its metric, and a dashboard when one of its metrics is collected, so the
interfaces and hardware dashboards appear when their bindings do. Counters are shown as rates, states under their
names, and every dashboard can be narrowed by region, availability zone, site, node and telemetry agent. grafana-sync
removes the two old dashboards from its folder at the next sync (unless `PRUNE_DASHBOARDS=false`); links or
bookmarks to them must be updated.
