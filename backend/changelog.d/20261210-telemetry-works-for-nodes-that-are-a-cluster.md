---
kind: fixed
title: Telemetry and the metric catalog work for nodes that are a cluster of assets
audience: admin
---
Rendering a telemetry agent's configuration, and listing the metric catalog, failed when a node's device was a cluster
of assets (`'AssetCluster' object has no attribute 'vendor'`). A cluster's platform is now read from its members: what
they agree on, and a model they differ in is left unknown.
