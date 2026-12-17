---
kind: added
title: Contact, location, NTP, syslog and SNMP communities on a FortiGate
---

ACEX now reads these from a FortiGate, compares them and writes them with a
patch. Adding an NTP server moves the unit from FortiGuard to its custom
servers. With prune, an NTP or syslog server that is not declared is removed,
except the last custom NTP server, which FortiOS keeps.

Three limits. A syslog server on another port than 514 is read but not written.
A community string is masked in the stored configuration, so a declared
community counts as present when the FortiGate has any, and none is removed. The
hosts that may query a community are added on the FortiGate.
