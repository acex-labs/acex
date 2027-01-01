---
kind: added
title: The calls of the session proxy, and a choice of how a session ends
audience: developer
---
`client.operations.ssh_sessions` has `attach`, `record` and `close`, which the
session proxy uses, and `sessions` and `commands`, which read the sessions that
went through it and the lines typed in them.
`client.inventory.node_instances.open_ssh_session(id, public_key, mode="auto")`
takes `mode`, `auto`, `tunnel` or `proxy`.
