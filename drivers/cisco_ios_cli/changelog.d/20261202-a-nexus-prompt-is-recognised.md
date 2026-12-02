---
kind: fixed
title: A Nexus switch no longer times out
audience: admin
---
NX-OS prints a space after its prompt (`switch# `), which the driver did not accept, so a collection ran into a timeout. A Nexus is also no longer stored as changed at every collection because of the `!Time:` line it writes in its running configuration.
