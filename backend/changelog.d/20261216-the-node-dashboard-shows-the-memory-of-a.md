---
kind: added
title: The node dashboard shows the memory of a FortiGate
---


A FortiGate gives its memory as a share, not in bytes, so the node dashboard did not show it. A node's dashboard
now has a "Memory utilization" graph, in percent, next to "Memory used". Each shows only for the nodes that give it:
a FortiGate has the first and a Cisco switch the second. The telemetry agent of a FortiGate reads the share in its
next telegraf.conf.
