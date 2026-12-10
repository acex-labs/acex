---
kind: added
title: A node's health in the metric catalog
audience: developer
---
The catalog has the domain `health`: per node, whether it answered no ping (`health.unreachable`) and how many of its
interfaces are down, discarding, erroring, above 80 % of their speed or flapping, and how many components are not ok.
The telemetry agents sum these up from the metrics they read (`MetricDefinition.summary_of`), so nothing binds them.
`MetricCatalog.sources_of` and `is_collected` tell what a metric comes from and whether it is there.
