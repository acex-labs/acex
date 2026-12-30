---
kind: added
title: client.workers.ai_runs runs the steps of AI agents' runs
audience: developer
---
`client.workers.ai_runs` has `step(run_id, step)` (an `AgentStep`),
`round(run_id, payload)` (a model round through the backend's gateway, as
`acex_ai.codec.Codec` events) and `events(run_id, payload)` (entries of the
run's transcript), for `/api/v1/workers/ai_runs`. `RestClient.request` takes a
`timeout` that replaces the client's for one request.
