---
kind: changed
title: Handle CVEs from the Python client
audience: developer
---
`client.cves` gains `sync()`, `targets()`, `target_synced()`, `set_state()`
and `events()`, and lists CVEs with their applicability and state.
`discover()`, `create()` and `update()` are gone: CVEs come from a sync
through `bulk_create()`.
