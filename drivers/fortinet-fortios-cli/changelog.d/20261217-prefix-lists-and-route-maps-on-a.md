---
kind: added
title: Prefix lists and route maps on a FortiGate
---

The driver reads and patches the prefix lists (`config router prefix-list`) and
the route maps (`config router route-map`) of a FortiGate, with their rules. A
route map statement names its prefix list and interface, which a patch writes
first, since FortiOS refuses a name it does not have. With prune, a route map,
a prefix list, or one of their entries that is not declared is deleted, route
maps before the prefix lists, since FortiOS refuses to delete a list that a
route map names. What else a route map holds (AS path, communities, IPv6, VRF,
dampening) is not read and not written.
