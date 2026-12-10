---
kind: changed
title: Grafana dashboards from the whole network down to one interface, with compliance and changes
breaking: true
audience: admin
---
The generated dashboards are now levels the network is looked at from, each a summary of the level under it: Global,
Region, Site, Node and Interface, with links from each row to the level under it. Two more look across them: Changes &
compliance, and Collection. They replace `acex-icmp-overview` and `acex-snmp-overview`, which grafana-sync removes from
its folder at the next sync (unless `PRUNE_DASHBOARDS=false`); update links and bookmarks to them. A panel appears when
what it shows is collected, the region level when some node has a region, and a large site shows its worst nodes
instead of a line per node. Telemetry now carries each node's `role` as a tag.

The dashboards read InfluxDB 3 with SQL: the generated InfluxDB datasource is now in SQL mode (Flight SQL) with the
token of the backend's InfluxDB settings, instead of InfluxQL with a bearer header. grafana-sync updates it at the next
sync.
