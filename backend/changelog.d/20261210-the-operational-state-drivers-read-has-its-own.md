---
kind: added
title: The operational state drivers read has its own API
---
`/api/v1/oper` holds what the drivers last read from each node, one snapshot per node and kind: the device's facts
(vendor, OS version, model, serial number) and its LLDP/CDP neighbours, each local port also by ACEX's identity of it.
Snapshots are listed by node, site, region or availability zone. Reading needs `oper.read`; the collection agent sends
the facts it reads and needs `oper.write` once permissions are enforced.
