---
kind: added
title: Query metrics and operational state from the command line
---
`acex metrics list` lists the metrics ACEX collects. `acex metrics query reachability.latency site=HQ -r 1h --by
node_id --stats` shows statistics per node; without `--stats` it shows the points, one column per series.
`--instant` gives one value per series, `--rate` or `--increase` reads a counter such as `interface.in_octets`, and
`--bits` shows bytes as bits. `acex oper kinds` and `acex oper show facts --site HQ` show what the drivers last
collected from the nodes.
