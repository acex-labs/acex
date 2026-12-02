---
kind: fixed
title: A node with many stored versions no longer stalls the API
audience: admin
---
Storing a collected configuration, and reading a node's latest one, first fetched every version stored for the node. With tens of thousands of versions that took tens of seconds and gigabytes of memory, and the API answered nothing else meanwhile, so agents ran into timeouts. Only the latest version is fetched now. This also makes compliance quicker for nodes with a long history.
