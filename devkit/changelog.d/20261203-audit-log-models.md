---
kind: added
title: Models of the audit log
audience: developer
---
`acex_devkit.models.audit` has `AuditEventResponse` and `AuditList`. A CVE's
`CveEventResponse` now says whether it comes from the audit log or is a change
ACEX observed (`source`).
