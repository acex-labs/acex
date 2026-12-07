---
kind: added
title: See how much ACEX is used
---

`GET /api/v1/audit/usage`, shown in the web interface under Activity, counts the active users per day and week and lists
the most visited pages and the most used functions of a period. It is counted from page views and from the calls that
change or run something, never from reads, and it names nobody. It needs the database target
(`ACEX_AUDIT_DATABASE_ENABLED`) and the permission `audit.read`; page figures need the click trail
(`ACEX_AUDIT_CLICKS`) and function figures `ACEX_AUDIT_CHANGES`. List the clients of the agents and workers in
`ACEX_AUDIT_EXCLUDE_CLIENTS`, or they are counted as users.
