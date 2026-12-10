---
kind: added
title: The network overview shows coverage, CVE exposure, full and flapping links, and where things are heading
audience: user
---
The network overview now shows how much of the inventory telemetry reaches and how many configurations were collected
within a day, the nodes exposed to critical CVEs and the CVE findings nobody has triaged, and the nodes with links above
80 % of their speed or flapping. A new Direction row shows compliance, CVE exposure and shadow changes over the last
week and problems over the last day, each with its change. The site overview lists the nodes of the inventory that
nothing measures. Without an InfluxDB 3 to read, no dashboard is offered.
