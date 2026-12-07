---
kind: changed
title: The Juniper Junos driver is published as acex-driver-juniper-junos-cli
breaking: true
audience: admin
---
The Juniper Junos driver is published as `acex-driver-juniper-junos-cli` and replaces `acex-driver-juniper-junoscli`, which gets no more releases. Its NED id is `juniper-junos-cli`: assets and ZTP methods that used the old id are moved to it when the backend is upgraded. A collection agent or worker needs the new client to load it.
