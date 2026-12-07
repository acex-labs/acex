---
kind: added
audience: developer
title: The node list takes several values for a filter
---
`GET /api/v1/inventory/node_instances` accepts `site`, `region`, `role`, `vendor`, `os`, `admin_status`, `provision_status` and `collection_status` more than once, as in `?site=hq&site=lund`. A node is listed when it has any of the values of a filter, and the filters still narrow each other and `q`.

`GET /api/v1/inventory/node_instances/filter_options` lists the roles, vendors and operating systems that nodes have, for a filter to offer.
