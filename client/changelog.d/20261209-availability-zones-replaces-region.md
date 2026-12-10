---
kind: changed
title: availability_zones replaces region_assignments
breaking: true
audience: developer
---
`client.inventory.region_assignments` is removed: place a site with `client.inventory.sites.create(...,
region=...)` or `update(id, availability_zone=...)`. `client.inventory.availability_zones` is new.
