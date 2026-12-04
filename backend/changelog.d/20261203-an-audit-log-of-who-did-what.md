---
kind: added
title: An audit log of who did what
---
`GET /audit` lists who started, queued again, cancelled and deleted jobs, and
who decided what about a vulnerability, the latest first, filtered by person,
action, subject and time. An entry is written together with the action it is
about and keeps the subject's name, so it can be read after a job is deleted.
Reading it needs the permission `audit.read`.

Assessing a vulnerability as an accepted risk, or granting it an exception,
needs the new permission `vulnerabilities.accept_risk`. A decision to live with
a vulnerability is also reopened when CISA lists it as exploited in the wild.
Add both permissions to the roles that should keep these rights before setting
`ACEX_AUTHZ_MODE=enforce`.
