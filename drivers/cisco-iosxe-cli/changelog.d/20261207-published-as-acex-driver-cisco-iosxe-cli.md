---
kind: changed
title: The Cisco IOS-XE driver is published as acex-driver-cisco-iosxe-cli
breaking: true
audience: admin
---
The Cisco IOS-XE driver is published as `acex-driver-cisco-iosxe-cli` and replaces `acex-driver-cisco-ioscli`, which gets no more releases. Its NED id is `cisco-iosxe-cli`: assets and ZTP methods that used the old id are moved to it when the backend is upgraded. A collection agent or worker needs the new client to load it.
