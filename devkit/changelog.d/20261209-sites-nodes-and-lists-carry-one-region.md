---
kind: changed
title: Sites, nodes and lists carry one region and an availability zone
breaking: true
audience: developer
---
New `AvailabilityZoneCreate`, `AvailabilityZoneUpdate` and `AvailabilityZoneResponse`. `SiteCreate` and
`SiteUpdate` take `region` or `availability_zone` (not both), and `SiteResponse` returns the site's region and
zone. `regions: list[str]` on nodes, logical nodes, topology nodes and software asset rows is replaced by
`region` and `availability_zone`. `RegionResponse` lists its availability zones. `RegionAssignmentCreate` and
`RegionAssignmentResponse` are removed.
