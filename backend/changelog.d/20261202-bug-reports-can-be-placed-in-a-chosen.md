---
kind: added
title: Bug reports can be placed in a chosen area in Azure DevOps
audience: admin
---
A bug report that is sent to Azure DevOps was created in the root of the project, where the board and the queries of a team do not show it. Set `ACEX_BUG_REPORT_ADO_AREA_PATH` to the area as Azure DevOps writes it (`Project\Team`) and the reports are created there. Without the setting they land in the root as before.

When Azure DevOps refuses a report, the backend log now says why: its own message, such as an area or a project that does not exist, or that the token is not accepted.
