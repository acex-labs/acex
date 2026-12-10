---
kind: added
title: A catalog of metrics and the models of a metrics query
audience: developer
---
`acex_devkit.metrics.MetricCatalog` holds the 32 metrics ACEX knows, by domain name (`reachability.latency`,
`interface.in_octets`), without their source, and says what is wrong with a query about one. `MetricQuery`,
`MetricsQueryRequest`, `MetricResult` and `MetricsQueryResponse` in `acex_devkit.models.metrics` are the shapes the
metrics API will take and answer.
