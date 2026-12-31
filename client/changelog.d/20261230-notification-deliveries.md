---
kind: added
title: client.workers.notifications gives what a delivery posts
audience: developer
---
`client.workers.notifications.request(delivery_id)` gives the `WebhookRequest`
of a notification delivery: the URL, the headers and the message. The URL
carries the right to post: never log it.
