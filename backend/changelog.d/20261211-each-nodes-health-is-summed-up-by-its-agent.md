---
kind: added
title: Each node's health is summed up by the telemetry agent that collects it
audience: admin
---
A telemetry agent now writes, once a minute and per node, the measurement `health`: whether the node answered no ping,
and how many of its interfaces are down, discarding, erroring, above 80 % of their speed or flapping, and how many fans
and power supplies are not ok. It is summed up in telegraf from what the agent collects, by an aggregator ACEX renders
into the agent's configuration; a flag is written only for what is collected. The network, region and site overviews
count their nodes by these rows.
