---
kind: added
title: Read the topology and its shared layout with client.topology
---
`client.topology.graph(layers=..., region=..., site=...)` returns the nodes
and the links, and `client.topology.layers()` the layers there are.
`positions()`, `save_positions()` and `reset_positions()` read and change the
shared layout of the Topology page.

`client.operations.lldp.topology()` is removed together with the route it
called. Use `client.topology.graph()` instead.
