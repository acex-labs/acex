---
kind: changed
title: acex node list --site matches the whole site name
---
The node list now matches a site by its whole name, ignoring case, so `--site hq` no longer also lists the nodes at `hq-2`. Give the full name of the site; a part of it finds nothing.
