---
kind: added
title: Each collection also sends the device's facts
---
When a node's driver reads facts (vendor, OS and version, model, serial number), the agent sends them to ACEX
after the configuration and the LLDP neighbours, and ACEX keeps the latest as the node's operational state. A
failure to read or send them is logged and does not fail the collection.
