---
kind: added
title: The asset list can leave out assets that are already in a cluster
audience: developer
---
`GET /api/v1/inventory/assets` takes a `clustered` filter next to `assigned`. `clustered=false` lists only assets that are not a member of an asset cluster, `clustered=true` only those that are. It combines with the other filters, including `q`.

`assigned=false` alone still lists assets that are in a cluster, since only a node counts as an assignment there.
