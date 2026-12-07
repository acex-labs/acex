---
kind: added
title: A driver for Waystream iBOS switches
---
Waystream switches running iBOS can be collected, compared and configured: hostname, domain name, SNMP location and contact, time zone, users, name servers, NTP and log servers, static routes, SNMP v2c read-only communities and trap receivers, IPv4 access lists, MST settings, and on interfaces the description, IP address, whether it is enabled, speed and duplex, VLANs, link aggregation and spanning tree port settings. Checked on an ASR7348-AC with iBOS 7.7.21-ED-R. Changes are live at once and are not saved to the startup configuration. iBOS has no VLAN names, so a declared VLAN name is not applied, and spanning tree is not switched on for a port. Its NED id is `waystream-ibos-cli`.
