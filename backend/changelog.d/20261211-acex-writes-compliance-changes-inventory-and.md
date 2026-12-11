---
kind: added
title: ACEX writes compliance, changes, inventory and CVEs to InfluxDB
audience: admin
---
With an InfluxDB 3 configured, ACEX writes each node's compliance whenever it is measured (every ten minutes, and at
once when the node's configuration changes), each change of a node's configuration with where it came from (`apply`
by a job, with the job and who ordered it, or `shadow` for any other), and every hour its inventory and exposure to
CVEs. The dashboards' compliance, change, coverage and CVE panels read these. A stored configuration now keeps where
its change came from; configurations stored before have none.
