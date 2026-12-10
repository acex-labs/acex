---
kind: changed
title: Nodes and sites show their region and availability zone
---
`find_nodes` and `get_node` return `region` and `availability_zone` instead of `regions`, and `find_nodes` can
filter on `availability_zone`. `list_sites` shows each site's region and zone, and `list_regions` lists the
availability zones and sites of each region.
