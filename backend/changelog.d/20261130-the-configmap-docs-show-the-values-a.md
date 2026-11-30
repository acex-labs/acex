---
kind: changed
title: The ConfigMap docs show the values a field takes, such as the STP mode
---
On Configs > Docs the Values column used to be empty for fields whose choices were only a note in the code. It now lists them, for example `rapid-pvst`, `pvst` and `mst` for the spanning tree `mode`, `in` and `out` for the direction of an ACL on a line, and the range of a number such as `hold_count` (1 to 10). The same goes for lists of fixed choices such as the LACP load balance algorithm. The component catalog (`GET /api/v1/config_components`) has them as `allowed_values`, `min_value` and `max_value` on each field. They only document: nothing rejects another value, and a field that takes one of a fixed set (`enum_values`) is unchanged.
