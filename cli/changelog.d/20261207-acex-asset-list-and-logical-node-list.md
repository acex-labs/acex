---
kind: changed
title: acex asset list and logical-node list match whole values
---
`acex asset list` now matches `--vendor`, `--os`, `--hardware-model` and `--ned-id`, and `acex logical-node list` matches `--role` and `--site`, by the whole value, ignoring case. `--os cisco_iosxe` finds those assets, but `--os ios` no longer does, and `--site hq` no longer also lists `hq-2`. Give the full value; a part of it finds nothing.
