---
kind: fixed
title: A vendor's state mapping applies to its own nodes only
audience: admin
---
The processor that maps a vendor's fan and power supply states to the catalog's passed every node's SNMP values, as
telegraf passes a metric matching any one key of a `tagpass`; with two vendors in one agent, states were mapped twice.
It is now narrowed by the node alone. Gauges are written as floats from every vendor, so that a scaled value and an
integer are one type in InfluxDB.
