---
kind: changed
title: The Cisco IOS (classic) driver is published as acex-driver-cisco-ios-cli
breaking: true
audience: admin
---
The Cisco IOS (classic) driver is published as `acex-driver-cisco-ios-cli` and replaces `acex-driver-cisco-ios-classic-cli`, which gets no more releases. Its NED id is `cisco-ios-cli`: assets and ZTP methods that used the old id are moved to it when the backend is upgraded. A collection agent or worker needs the new client to load it.
