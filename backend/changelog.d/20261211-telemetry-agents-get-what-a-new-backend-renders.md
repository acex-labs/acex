---
kind: fixed
title: Telemetry agents get the config a new backend version renders
audience: admin
---
A telemetry agent fetches its `telegraf.conf` only when its revision changes, and a new backend version or new metric
bindings change what is rendered without anyone editing the agent, so a running agent kept writing what the previous
version rendered (e.g. `ping` and `snmp` instead of `reachability` and `system`). The backend now remembers a digest of
the config each agent was last given, secrets masked, and the first poll of an agent after the backend starts bumps
its revision when what it renders differs. Agents running when this version is rolled out get a new config once.
