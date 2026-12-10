---
kind: added
title: Metrics and operational state resources
audience: developer
---
`client.observability.metrics` reads the metric catalog (`list()`), the values of a label (`label_values(label,
metric=, start=, filter=)`) and answers a batch of `MetricQuery` (`query(*queries)` → `MetricsQueryResponse`).
`client.oper` reads what the drivers last collected per node: `kinds()`, `list(kind, node_id=, site=, region=,
availability_zone=)`, `get(kind, node_id)`, and `upload(payload)` for a collector's `FactsUpload` or
`LldpNeighborsUpload`.
