---
kind: changed
title: A backlog of the vulnerabilities to fix
---
`GET /cves?backlog=true` lists what is to be fixed: vulnerabilities
acknowledged for remediation, and risks accepted or exceptions whose review
date has passed while the vulnerability still applies. `sort=backlog` puts
the overdue first, then CISA's due dates, then the most severe.

A risk accepted until a date, or an exception, is no longer reopened when its
review date passes: it stays acknowledged, is marked `overdue` and moves to the
backlog, and its history notes the date that passed. A decision that a
vulnerability does not apply still goes back to triage when its date passes.
A remediation counts as resolved once no asset runs what the vulnerability
describes, no longer while it is only unknown whether one does.
