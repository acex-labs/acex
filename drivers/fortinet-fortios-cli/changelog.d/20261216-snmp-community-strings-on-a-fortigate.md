---
kind: fixed
title: SNMP community strings on a FortiGate are hidden in the stored configuration
---

A FortiGate prints its SNMP community strings in clear, and ACEX stored them
that way. Anyone who could read a collected configuration could read them.
They are now hidden like passwords, for the FortiGate itself and for the
FortiSwitches and FortiAPs it manages. Configurations collected before this
release still hold the strings in clear. Change the community strings if more
people can read those than should know them.
