---
kind: added
title: Send bug reports and feature requests to any system with a webhook
audience: admin
---
A report from the web interface can now also go to a webhook: ACEX sends it as JSON in a POST, with the token as a
bearer if you set one. What the receiver makes of it, a card, a ticket or a message, is up to it. The target is off
until `ACEX_BUG_REPORT_WEBHOOK_URL` is set; `ACEX_BUG_REPORT_WEBHOOK_TOKEN` is optional. Both are kept secret and never
written to the log. It works beside Slack, Azure DevOps and the folder, and one that refuses the report does not stop
the others.

A report is now either a `bug` or a `feature_request`. A report that does not say is a bug, so what sends reports today
keeps working. Slack and Azure DevOps title a feature request as one.

The body and the settings are in the integrations guide.
