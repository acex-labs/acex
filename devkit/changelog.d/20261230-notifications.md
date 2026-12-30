---
kind: added
title: Models of notification destinations and deliveries
audience: developer
---
`acex_devkit.models.notification` has `DestinationCreate`, `DestinationUpdate`
and `DestinationResponse`, `DeliveryResponse`, `Notification` with its facts and
items, and the worker's `WebhookJob`, `WebhookRequest` and `WebhookResult`.
`AIAgentBase` and `AIAgentUpdate` have `destinations`, `AIRunStart` has
`destination_ids` and `AIRunDetail` has `deliveries`.
