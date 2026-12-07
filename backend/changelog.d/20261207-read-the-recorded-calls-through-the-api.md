---
kind: added
title: Read the recorded calls through the API
---

`GET /api/v1/audit` now lists the recorded calls as well as the entries of actions. The list still holds only the entries
of actions unless you ask for more, so what is recorded does not bury the jobs and the decisions about vulnerabilities:
`method` or `status` makes it list the calls, `route` or `session_id` the calls and the click trail, and `kind=calls`,
`kind=trail` or `kind=all` asks outright. `since` and `until` also find a joined read that was open during the time.

`GET /api/v1/audit/sessions/{session_id}` lists what one session did, the first call first, and does not say who made
the calls. It needs the new permission `audit.sessions.read`, which lets a person read a session and nothing else, for
a support role that follows up a problem from its session id without being allowed to read the whole log. Add the
permission to the roles that should have it; the example roles in `keycloak/realm-export.json` have it already.
