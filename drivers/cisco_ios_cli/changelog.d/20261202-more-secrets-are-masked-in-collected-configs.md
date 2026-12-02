---
kind: fixed
title: More secrets are masked in collected configurations
audience: admin
---
These were stored as the device printed them and are now masked: the keys of an SNMPv3 user, the community of an SNMP trap receiver, TACACS+ and RADIUS keys, `password` lines (on a line or a routing neighbour, for example), `key-string`, NTP, OSPF, IS-IS, HSRP and VRRP authentication keys and the ISAKMP key.

Configurations stored before the upgrade are not changed. A node with such a line is stored as a new version at its first collection after the upgrade, with the values masked.
