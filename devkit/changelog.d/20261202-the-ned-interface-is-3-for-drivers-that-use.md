---
kind: changed
audience: developer
title: The NED interface is 3, for drivers that use the action list
---
`NED_INTERFACE` is 3. Interface 3 adds the action list of `acex_devkit.models.actions`: a driver whose `Actions` take the params of that list declares `interface_version = 3`, and an agent or a worker of interface 2, which has no such models, refuses it with a reason instead of failing to load it.

A driver written for interface 2 needs no change: a process of interface 3 runs it as it is.
