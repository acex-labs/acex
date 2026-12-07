---
kind: added
title: Record the calls made to the API in the audit log
---

ACEX can now keep a record of every call that changes or runs something, and of
every time a stored device login is read: who made it, when, which route, which
ids were in the path, how it ended and which session it came from. What the
call carried, its query, headers and token are never recorded. A call that was
refused is recorded too. Reads can be recorded as well, with `ACEX_AUDIT_READS=true`:
reads that are the same are joined into one row with a count, because the web
interface reads by itself every few seconds.

It is off until you switch it on with `ACEX_AUDIT_CHANGES=true` and say where to
keep it, `ACEX_AUDIT_DATABASE_ENABLED=true` for the ACEX database and
`ACEX_AUDIT_LOG_ENABLED=true` for one JSON line per call in the log. The person
is written as a pseudonym that needs `ACEX_AUDIT_PSEUDONYM_KEY`, or as a name or
not at all with `ACEX_AUDIT_USER_ID`. Calls by the agents and workers can be
left out with `ACEX_AUDIT_EXCLUDE_CLIENTS`. The API does not start if recording
is on without a place to keep it.
