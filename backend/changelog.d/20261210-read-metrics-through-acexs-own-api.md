---
kind: added
title: Read metrics through ACEX's own API
---
`GET /api/v1/observability/metrics` lists the metrics ACEX knows (reachability, system, hardware, interfaces) and
`POST /api/v1/observability/metrics/query` answers a batch of queries about them: over a window or as one value, folded
by site, region or any label, counters as a rate or an increase, in bits when asked, with statistics and a comparison
with the same window earlier. Interfaces come by the device's name and by ACEX's identity of the port. The metrics are
read from the configured InfluxDB 3 output, so the API answers 503 without one. It needs the permission
`observability.metrics.read`.
