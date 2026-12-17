---
kind: added
title: VLAN interfaces and loopbacks on a FortiGate
---

ACEX now reads the VLAN interfaces and loopbacks of a FortiGate, compares them
and writes them with a patch: address, description, status, and with the new
FortiOS interface settings the parent of a VLAN, the role and the services that
answer on it.

A loopback is named by its index, `loopback0`, and one with another name is left
alone. Physical ports, hard switches, aggregates and tunnels are not read. An
interface is never removed: FortiOS keeps a firewall address for it and refuses
to delete the interface until that is gone, so a removal is listed as not
written.
