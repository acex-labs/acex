---
kind: added
title: The memory of a FortiGate is a metric
---


`system.memory_utilization` (percent, no labels) is a new metric in the catalog: the share of a node's memory in
use, for a node that gives its memory as a share and not in bytes. A FortiGate has it, read from `fgSysMemUsage`,
and has no `system.memory_used` or `system.memory_free`, since FortiOS gives no memory in bytes and a figure made from
its whole-percent share and its capacity would claim more than the device says. A client that reads memory should
ask for `memory_utilization` as well as `memory_used`.
