---
kind: added
title: Keep a click trail of the web interface
---

With `ACEX_AUDIT_CLICKS=true` the web interface sends the pages that are opened, the buttons and links that are clicked,
with their label, and the errors of the page, and ACEX keeps them with the calls to the API. The trail of a session
(`GET /api/v1/audit/sessions/{session_id}`) shows the clicks and the calls together in time order, so a problem can be
followed step by step from the session id in a bug report. What someone types is not sent. A label can hold the name of
what was clicked, such as a node or a site, so decide who may read the trail before you switch it on.

It is off by default, needs a place to keep it (`ACEX_AUDIT_DATABASE_ENABLED` or `ACEX_AUDIT_LOG_ENABLED`), and follows
`ACEX_AUDIT_USER_ID`, `ACEX_AUDIT_EXCLUDE_CLIENTS` and `ACEX_AUDIT_DATABASE_RETENTION_DAYS` as the calls do.
