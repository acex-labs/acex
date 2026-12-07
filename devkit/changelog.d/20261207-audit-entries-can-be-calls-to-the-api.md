---
kind: added
title: An audit entry can be a call to the API, and a session's calls can be listed
audience: developer
---
`AuditEventResponse` has `method`, `route`, `path_params`, `status`, `session_id`, `last_at` and `count`, which are set
only for a recorded call to the API and are `None` for the entries of actions. `AuditSessionEntry` and
`AuditSessionList` hold the calls of one session without who made them.
