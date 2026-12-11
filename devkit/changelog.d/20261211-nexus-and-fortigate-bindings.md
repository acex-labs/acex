---
kind: added
title: Bindings for Nexus and FortiGate, and per OS version
audience: admin
---
The metric bindings now read NX-OS memory (CISCO-PROCESS-MIB) and its fans and power supplies
(CISCO-ENTITY-FRU-CONTROL-MIB, named by ENTITY-MIB), and the CPU of a FortiGate per processor. A rule can match a range
of OS versions in the OS's own notation (`version: ">=9.3(1), <10.2.1"`), take a label from a row's index
(`labels: {cpu: index}`), keep only some rows of its table (`where`), and scale by any factor (`scale: 1024` for
kilobytes). `python -m acex_devkit.metrics os` shows the coverage per OS.
