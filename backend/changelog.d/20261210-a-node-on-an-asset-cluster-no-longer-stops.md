---
kind: fixed
title: A node on an asset cluster no longer stops telemetry and dashboards
---
A node that stands on an asset cluster, such as a switch stack, made ACEX fail when it worked out what each node is
for telemetry: a cluster has no vendor or model of its own. The configuration of every telemetry agent with such a
node failed, so the agent measured none of its nodes, and the generated Grafana dashboards could not be listed, so
grafana-sync added none of them. A cluster's node now counts as the cluster's first member.
