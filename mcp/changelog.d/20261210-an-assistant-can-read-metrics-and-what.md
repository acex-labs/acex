---
kind: added
title: An assistant can read metrics and what the drivers collected
---
`list_metrics` lists the time series ACE-X collects, such as latency, CPU and interface traffic, and
`query_metrics` reads one over a window: statistics per series by default, points when asked for, and a baseline
from an earlier window to tell what is unusual. `get_oper_state` reads the facts or LLDP neighbours last collected
from nodes.
