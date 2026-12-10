---
kind: added
title: The metric catalog says what is collected, and errors say why there are no metrics
audience: developer
---
`GET /api/v1/observability/metrics` gives each metric `collected`: whether some telemetry agent collects it now. Without
an InfluxDB 3 the query endpoints answer 503 with `{"code": "not_configured", "message": ...}`, and when InfluxDB does not
answer 502 with `{"code": "unavailable", ...}`; in a batch each failed query has `error_code` (`invalid`,
`unavailable`, `failed`). The catalog has a node's health (`health.*`), summed up by the telemetry agents.
