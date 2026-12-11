---
kind: added
title: Interfaces, CPU, memory, fans and power supplies are collected over SNMP
audience: admin
---
The metric bindings now read every interface metric of the catalog from the standard IF-MIB and EtherLike-MIB, for
any vendor: traffic, packets, discards, errors, speed and state, one row per interface named by `ifDescr`, the name the
drivers read back to a port. For Cisco they also read CPU (CISCO-PROCESS-MIB), memory per pool (CISCO-MEMORY-POOL-MIB)
and the state of fans and power supplies (CISCO-ENVMON-MIB). A binding's table can be joined by other tables indexed
alike (`joined`), so that columns of ifTable, ifXTable and dot3StatsTable make one row. Telemetry agents get the new
inputs in their next configuration.
