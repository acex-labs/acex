---
kind: added
title: Workers post notifications to Teams, Slack and webhooks
audience: admin
---
A worker takes the deliveries of notifications from the queue
`acex.notifications.webhooks` and posts the message the backend wrote to the
destination: a Teams or Slack channel, or any webhook. It needs to reach the
destinations, and its service account needs `notifications.report`, which
`*.report` covers. The destination's URL is never logged.
