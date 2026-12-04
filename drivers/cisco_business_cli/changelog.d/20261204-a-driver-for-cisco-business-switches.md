---
kind: added
title: A driver for Cisco Business switches (Catalyst 1300, CBS250, CBS350)
---
ACEX can now reach a Cisco Business switch over SSH, read its configuration, compare it with the one you declare and apply the difference. It understands the hostname, domain name, location, contact, login banner and default gateway, the time zone, local users, the spanning tree priority, VLANs and their names, DHCP snooping, DNS, SNTP and syslog servers, read-only SNMP communities and trap receivers, IPv4 access lists, interfaces including VLAN interfaces and port-channels, and static routes. Every other line is listed as one ACEX has no field for yet, and secrets are masked before the configuration is stored.

Checked on a C1300-48T-4G with firmware 4.1.3.36 only. A change is not saved to the startup configuration. A patch never removes an interface, a user or the SSH server, and never changes the address ACEX manages the switch on. Routes, uplink ports and the default gateway are not protected in that way.
