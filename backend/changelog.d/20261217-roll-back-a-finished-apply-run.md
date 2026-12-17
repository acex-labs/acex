---
kind: added
title: Roll back a finished apply run
---
`POST /operations/patch/rollback` plans putting back what an apply run changed, on the nodes you choose. The plan is made like any other: each node is read, the patch that brings it back to its configuration from before the run is rendered within what the run touched on the node, and you review it and apply it with `/operations/patch/apply`. What the run touched is recorded by the keys the node's own configuration gives, so a component the intent names apart from what the node reads it as, such as an NTP server with a label, is found too. It works for a run that succeeded and for one that failed partway, on any node whose configuration from before the run is still stored. A secret the run changed cannot be put back, so it is listed in the plan and the result says the node was not fully put back. A plan that is a rollback cannot itself ask to be rolled back if it fails.
