---
kind: added
title: A bug report shows the session it was sent from
---

A bug report now carries the id of the session it was sent from, the header `X-ACEX-Session` that the web interface and
`acex_client` send with their calls. It is shown in the Azure DevOps work item and in the Slack message, and written to
the report in the folder. With the audit log recording calls, the id leads to what the person did and ran before the
problem. A report sent without a session id works as before.

`ACEX_BUG_REPORT_INCLUDE_REPORTER=false` leaves the reporter's id and email out of a report, so that it names only the
session. The default is `true`, which is how reports have always been.
