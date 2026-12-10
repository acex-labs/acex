---
kind: changed
title: A site is in one region, directly or through an availability zone
breaking: true
---
A region can now be divided into availability zones, such as data centres or power feeds. A site is placed
either directly in a region or in one of its availability zones, and its region follows from the zone.

A site can no longer be in several regions. When upgrading, each site keeps the region it was first added to;
the other memberships are listed in the migration's log, so you can create availability zones or place those
sites again by hand. The upgrade stops if two regions or two sites share a name: rename them first.

Sites now always live in ACEX's database; the option to read them from an integration plugin is removed.
`/inventory/region_assignments` is replaced by `region` or `availability_zone` on the site, and
`/inventory/availability_zones` is new. Lists of nodes, logical nodes, topology nodes and software assets carry
`region` and `availability_zone` instead of `regions`, and can be filtered on `availability_zone`. Telemetry
writes an `availability_zone` tag and polls a node once, not once per region.
