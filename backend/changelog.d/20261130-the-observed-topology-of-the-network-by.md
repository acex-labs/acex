---
kind: added
title: The observed topology of the network, by region or site, with a shared layout
---
`GET /api/v1/topology` gives the nodes and the links of the whole network, of
some regions (`region`) or of one site (`site`). The links come from layers.
The first one is `lldp`, the neighbours that the devices last reported over
LLDP or CDP, and `GET /api/v1/topology/layers` lists the layers there are. A
link that both ends report is one link, and a neighbour that is not in the
inventory is shown as an unmanaged node.

The layout of the Topology page is shared by everyone: `GET`, `PUT` and
`DELETE /api/v1/topology/positions` read, save and reset where the nodes,
sites and regions lie.

`GET /api/v1/operations/lldp_neighbors/topology` is removed. Use
`GET /api/v1/topology` instead.
