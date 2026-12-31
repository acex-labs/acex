---
kind: added
title: Notification destinations, and AI agents' reports sent to them
audience: admin
---
ACE-X posts messages to notification destinations: a Teams channel through a
Workflows webhook, a Slack channel through an incoming webhook, or any HTTP
endpoint, signed with HMAC-SHA256 when it has a secret. They are kept under
`/api/v1/notifications/destinations`; their URLs go into the credential store
and are never returned, and `test` posts a test message. Each message to a
destination is a delivery, listed under `/api/v1/notifications/deliveries`.

An AI agent names the destinations its reports go to, each with the least
severity a report needs (`warning` unless told otherwise), and a task can be
given destinations of its own. A worker posts the messages from the queue
`acex.notifications.webhooks`; one that may go through later is tried again
after a minute and after five. Set `ACEX_NOTIFICATIONS_WEB_URL` to the web
interface's address so that messages link back to ACE-X. Reading needs
`notifications.read`, changing `notifications.write`, and the worker
`notifications.report` (covered by `*.report`). See docs/guides/notifications.md.
