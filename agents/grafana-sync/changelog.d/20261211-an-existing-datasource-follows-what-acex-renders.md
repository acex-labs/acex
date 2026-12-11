---
kind: fixed
title: An existing datasource follows what ACEX renders
audience: admin
---
A datasource that already existed in Grafana was never updated, so it kept what an older ACEX made of it: after the
dashboards moved to SQL, the InfluxDB datasource stayed in InfluxQL and every panel failed. When what ACEX wants
changes, the agent now replaces an existing datasource with it (`PUT /api/datasources/uid/{uid}`). Manual edits of an
ACEX datasource are replaced too; set its credentials in the backend's InfluxDB settings instead.
