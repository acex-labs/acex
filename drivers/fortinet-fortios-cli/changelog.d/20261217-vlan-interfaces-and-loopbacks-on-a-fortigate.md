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

The interfaces are read as members of the default network instance, which is
VRF 0, and the VLANs they carry as its VLANs, so a node that holds what is
declared has nothing left to write and nothing listed as not written. An
interface the node already has is entered by its name and not given its type
again, because FortiOS takes the role of an interface back when the type is set
again together with another setting.
