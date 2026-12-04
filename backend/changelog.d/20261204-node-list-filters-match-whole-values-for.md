---
kind: changed
audience: developer
breaking: true
title: Node list filters match whole values for site, role, vendor and os
---
`site`, `role`, `vendor` and `os` on the node list used to match a part of the value, so `site=hq` also listed the nodes at `hq-2` and `role=cor` listed `core`. They now match the whole value, ignoring case.

`hostname` is still matched as a part of the name and `management_connection_ip` as the start of the address, and `region` works as before. A script or `acex node list --site` that gave only the start of a site name has to give the whole name.
