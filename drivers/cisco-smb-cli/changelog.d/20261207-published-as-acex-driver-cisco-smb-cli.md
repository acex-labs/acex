---
kind: changed
title: The Cisco SMB driver is published as acex-driver-cisco-smb-cli
breaking: true
audience: admin
---
The Cisco SMB driver is published as `acex-driver-cisco-smb-cli` and replaces `acex-driver-cisco-business-cli`, which gets no more releases. Its NED id is `cisco-smb-cli`: assets and ZTP methods that used the old id are moved to it when the backend is upgraded. A collection agent or worker needs the new client to load it.
