---
kind: added
title: FortiOS interface settings for a VLAN or a loopback
---

A FortiGate VLAN needs the interface it sits on, and FortiOS gives an interface a
role and a list of services. `FortinetFortiOSInterface` declares them on a
subinterface or a loopback. It declares the role and services whole: the role is
`undefined` and no service answers unless it says otherwise.
