---
kind: changed
audience: developer
breaking: true
title: List filters match whole values for sites, logical nodes and assets
---
These filters used to match a part of the value, so `site=hq` also listed `hq-2` and `os=ios` listed `cisco_iosxe`. They now match the whole value, ignoring case, as the node list's filters do:

- sites: `city` and `country`
- logical nodes: `role` and `site`
- assets: `vendor`, `os`, `hardware_model` and `ned_id`

The filters on a name or a number, `name`, `display_name`, `hostname` and `serial_number`, are still matched as a part of the value, and `region` works as before. A script, `acex asset list` or an AI assistant that gave only the start of a value has to give the whole value.
