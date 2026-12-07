---
kind: added
title: A session's entries can be steps of the click trail
audience: developer
---
`AuditSessionEntry` has `kind` (`call`, `page`, `click` or `error`) and `label`, and its `method` and `status` are `None`
for a step of the trail. `AuditTrailEvent`, `AuditTrailBatch` and `AuditTrailSettings` are what the web interface sends
to `POST /api/v1/audit/trail` and asks of `GET /api/v1/audit/trail`.
