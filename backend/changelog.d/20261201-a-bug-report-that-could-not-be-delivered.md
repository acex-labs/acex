---
kind: fixed
title: A bug report that could not be delivered is no longer answered as sent
---
When a bug report reached none of the places it is sent to (Slack, Azure DevOps or a folder), the web interface still said "Report submitted! The team has been notified." and the report was lost. It now says that it failed, and what you wrote stays in the form.

For whoever runs ACEX: the API answers 502 when every configured target failed and 503 when none is configured, and the backend log says which. The folder is set with `ACEX_BUG_REPORT_FILE_DIR`; `BUG_REPORT_FILE_DIR` without the prefix is not read. The integrations guide lists the settings.
