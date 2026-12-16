---
kind: fixed
title: The interface metrics of a FortiGate name each interface
---


A FortiGate leaves the interface description (`ifDescr`) empty, so the traffic,
error and status series of all its interfaces carried the same empty
`interface` tag and could not be told apart. The bindings now read the
interface name (`ifName`: `wan`, `lan1`, `ssl.root`) for FortiGate nodes. Other
vendors are unchanged. Telemetry agents get the new names in their next
telegraf.conf; series already stored under an empty tag stay as they are.
