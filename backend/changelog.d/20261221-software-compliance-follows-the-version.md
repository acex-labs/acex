---
kind: fixed
title: Software compliance follows the version the device runs
---
A switch that was upgraded after it was onboarded kept its old version in Software compliance, so a device on the
recommended release could show as not allowed. The collection agent already read the version from each device but
nothing used it. The asset's OS version is now set to the version the device reports each time the agent collects it,
every 6 hours by default (set per agent under Settings > Collection agents).

Only the version is taken from the device; the asset's OS, hardware model and serial number are not changed. A version
typed by hand on an asset is replaced by the device's at the next collection. The members of a stack or cluster are not
updated, because the device cannot say which member it is reporting.
