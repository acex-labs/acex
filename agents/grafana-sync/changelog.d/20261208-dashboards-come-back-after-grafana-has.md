---
kind: fixed
title: Dashboards come back after Grafana has been restarted
audience: admin
---
The sync agent only wrote to Grafana when the dashboards in ACEX changed. A Grafana without a persistent database is
empty after a restart, so the dashboards stayed away until the agent was restarted too. Every round the agent now
checks that Grafana still has the datasource and the dashboards, and puts back what is missing.
